#!/usr/bin/env bash
# Keep an independent instance of the currently serving image available while
# Compose replaces api. Requires backward-compatible migrations and Nginx.
set -euo pipefail
cd /opt/jucheng/deploy
rev="${1:?target revision}"
old="${2:?currently served revision}"
[[ "$rev" =~ ^[a-f0-9]{40}$ && "$old" =~ ^[a-f0-9]{40}$ ]]
exec 7>>api-switch.lock
flock -n 7
api=$(docker compose ps -q api)
gateway=$(docker compose ps -q nginx)
oldimage=$(docker inspect --format '{{.Image}}' "$api")
image=$(docker inspect --format '{{.Config.Image}}' "$api")
[[ "$image" = deploy-api && "$oldimage" =~ ^sha256:[0-9a-f]{64}$ ]]
bridge="jc-api-bridge-${rev:0:12}"
stamp="jc-switch-${rev:0:12}"
health() {
    docker exec "$1" python -c 'import json,sys,urllib.request
r=json.load(urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=3))
sys.exit(0 if r.get("status")=="ok" and r.get("revision")==sys.argv[1] else 1)' "$2" 2>/dev/null
}
wait_api() {
    for _ in $(seq 1 60); do
        if health "$1" "$2"; then return 0; fi
        sleep 1
    done
    return 1
}
wait_gateway() {
    for _ in $(seq 1 35); do
        if curl -sSf --noproxy '*' --resolve juchengcc.com:443:127.0.0.1 --max-time 4 -i https://juchengcc.com/health 2>/dev/null |
            python3 -c 'import json,sys
head,body=sys.stdin.read().replace("\r","").split("\n\n",1)
r=json.loads(body)
assert r.get("status")=="ok" and r.get("revision")==sys.argv[1]
assert ("x-jc-bridge: active" in head.lower())==(sys.argv[2]=="bridge")' "$1" "$2" 2>/dev/null; then return 0; fi
        sleep 1
    done
    return 1
}
drain() {
    # Old workers finish in-flight streams before the corresponding API is stopped.
    for _ in $(seq 1 200); do
        workers=$(docker top "$gateway" -eo pid,args) || return 1
        if [[ "$workers" != *"worker process is shutting down"* ]]; then return 0; fi
        sleep 5
    done
    return 1
}
restore_gateway() {
    normalize_static_permissions
    docker exec "$gateway" sh -eu -c '
      cd /etc/nginx
      cp "$1.original" "$1.next"
      mv "$1.next" nginx.conf
      nginx -t
      nginx -s reload
    ' sh "$stamp" && wait_gateway "$1" main && drain
}
finish_bridge() {
    docker stop -t 90 "$bridge" >/dev/null
    docker rm "$bridge" >/dev/null
    docker exec "$gateway" sh -c 'cd /etc/nginx && rm -f "$1.original" "$1.site" "$1.next"' sh "$stamp"
}
normalize_static_permissions() {
    # Candidate releases can arrive through a root-owned staging directory.
    # Keep the static tree readable by the nginx worker before any gateway
    # reload, otherwise a valid release becomes a site-wide 403.
    [[ -d /opt/jucheng/frontend/dist ]] || return 0
    chmod 755 /opt/jucheng/frontend /opt/jucheng/frontend/dist
    find /opt/jucheng/frontend/dist -type d -exec chmod 755 {} +
    find /opt/jucheng/frontend/dist -type f -exec chmod 644 {} +
}
set_revision() {
    python3 - "$1" <<'PY'
from pathlib import Path
import sys
p = Path('.env')
lines = [line for line in p.read_text().splitlines() if not line.startswith('APP_REVISION=')]
p.write_text('\n'.join(lines) + '\nAPP_REVISION=' + sys.argv[1] + '\n')
p.chmod(0o600)
PY
}
phase=before
on_exit() {
    rc=$?
    trap - EXIT
    if [[ "$rc" -eq 0 ]]; then return; fi
    set +e
    if [[ "$phase" == replacing ]]; then
        echo 'Candidate failed. Restoring the prior image behind the bridge.' >&2
        set_revision "$old" && docker tag "$oldimage" "$image" &&
          docker compose up -d --no-deps --no-build --pull never --force-recreate api &&
          wait_api "$(docker compose ps -q api)" "$old" || { echo 'Bridge retained. Check API.' >&2; exit "$rc"; }
    fi
    if [[ "$phase" == routing || "$phase" == replacing ]]; then
        restore_gateway "$old" && finish_bridge || echo 'Bridge retained. Check gateway.' >&2
    elif [[ "$phase" == started ]]; then
        docker stop -t 20 "$bridge" >/dev/null && docker rm "$bridge" >/dev/null
    fi
    exit "$rc"
}
trap on_exit EXIT
normalize_static_permissions
health "$api" "$old"
docker top "$gateway" -eo pid,args >/dev/null
wait_gateway "$old" main
docker exec "$gateway" nginx -t
docker exec "$gateway" sh -eu -c '
    cd /etc/nginx
    test ! -f "$1.original"
    test "$(ls conf.d/*.conf)" = conf.d/default.conf
    grep -Fq "include /etc/nginx/conf.d/*.conf;" nginx.conf
    grep -Fq "location /health { proxy_pass http://api:8000/health;" conf.d/default.conf
' sh "$stamp"
# No host ports, no migrations, no scheduled jobs on the bridge.
docker tag "$oldimage" "jc-api-previous:$old"
docker compose -f docker-compose.yml -f - run -d --no-deps --name "$bridge" \
    -e "APP_REVISION=$old" -e SCHEDULER_ENABLED=false -e SCHEDULER_SYNC_ONLY=false \
    api uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2 --proxy-headers --forwarded-allow-ips='*' <<YAML
services:
  api:
    image: jc-api-previous:$old
    pull_policy: never
YAML
phase=started
wait_api "$bridge" "$old"
# Use the running site's configuration, including any installation-specific locations.
docker exec "$gateway" sh -eu -c '
    cd /etc/nginx
    cp nginx.conf "$1.original"
    sed -e "s#http://api:8000#http://$2:8000#g" -e "s#location /health {#location /health { add_header X-JC-Bridge active always;#" conf.d/default.conf > "$1.site"
    sed "s#include /etc/nginx/conf.d/.*[.]conf;#include /etc/nginx/$1.site;#" nginx.conf > "$1.next"
    grep -Fq "include /etc/nginx/$1.site;" "$1.next"
    nginx -t -c "/etc/nginx/$1.next"
' sh "$stamp" "$bridge"
phase=routing
docker exec "$gateway" sh -eu -c 'cd /etc/nginx; mv "$1.next" nginx.conf; nginx -s reload' sh "$stamp"
wait_gateway "$old" bridge
drain
echo 'Bridge healthy. Prior gateway workers drained.'
phase=replacing
set_revision "$rev"
docker compose up -d --no-deps --no-build --pull never --force-recreate api
wait_api "$(docker compose ps -q api)" "$rev"
# If restoring the normal route fails, keep both healthy instances for inspection.
phase=ready
restore_gateway "$rev"
finish_bridge
echo "Gateway serves $rev"
