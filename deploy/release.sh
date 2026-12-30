#!/usr/bin/env bash
# Deploy a tested, committed checkout to the existing installation, with backup and version checks.
set -euo pipefail
SERVER="${SERVER:?Set SERVER to the configured production SSH host}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REVISION="$(git -C "$ROOT" rev-parse HEAD)"
RELEASE_ID="$(TZ=Asia/Shanghai date +%Y%m%d-%H%M%S)-${REVISION:0:12}"
RELEASE_DIR="/opt/jucheng/deploy/releases/$RELEASE_ID"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 "$SERVER")
test "${1:-}" != "--seed" || { echo 'Production releases never seed the database'; exit 2; }
test -z "$(git -C "$ROOT" diff --name-only HEAD -- backend/app backend/alembic backend/scripts frontend/src frontend/scripts frontend/vite.config.js frontend/package.json frontend/package-lock.json deploy)" || { echo 'Commit release sources before deployment'; exit 2; }
test -z "$(git -C "$ROOT" ls-files --others --exclude-standard -- backend/app backend/alembic backend/scripts frontend/src frontend/scripts deploy)" || { echo 'Release contains untracked source files'; exit 2; }
(cd "$ROOT/frontend" && npm run build)
node --input-type=module - "$ROOT" "$REVISION" <<'JS'
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
const [root, revision] = process.argv.slice(2);
const { buildInfo } = await import(pathToFileURL(root + '/frontend/scripts/build-info.mjs'));
const actual = JSON.parse(fs.readFileSync(root + '/frontend/dist/build-info.json', 'utf8'));
if (actual.revision !== revision || actual.source_sha256 !== buildInfo().source_sha256) throw new Error('Build does not match release sources');
JS
"${SSH[@]}" 'test -f /opt/jucheng/backend/.env && test -f /opt/jucheng/deploy/.env && docker info >/dev/null && test "$(df -Pk /opt/jucheng | awk '\''NR==2 {print int($4/1048576)}'\'')" -ge 8'
"${SSH[@]}" bash -s -- "$RELEASE_DIR" "$REVISION" < "$ROOT/deploy/prepare-release.sh"
"${SSH[@]}" "test -s '$RELEASE_DIR/database.contents' && test -s '$RELEASE_DIR/files.contents' && test -s '$RELEASE_DIR/previous-application.tar.gz' && test -s '$RELEASE_DIR/previous-image.txt' && test -s '$RELEASE_DIR/previous-revision.txt'"
# Exclude local test data and credentials; installed production configuration remains authoritative.
rsync -az -e 'ssh -o BatchMode=yes' --exclude '._*' --exclude '.venv' --exclude 'var' --exclude 'node_modules' --exclude '.env' --exclude '__pycache__' --exclude '.pytest_cache' --exclude '*.pyc' --exclude 'samples' "$ROOT/backend/" "$SERVER:/opt/jucheng/backend/"
rsync -az -e 'ssh -o BatchMode=yes' --exclude '._*' --exclude '.env' --exclude 'app.env' --exclude 'docker-compose.override.yml' --exclude 'certs' --exclude 'nginx.conf' --exclude 'backups' --exclude 'releases' "$ROOT/deploy/" "$SERVER:/opt/jucheng/deploy/"
chmod -R a+rX "$ROOT/frontend/dist"
rsync -az -e 'ssh -o BatchMode=yes' --exclude '._*' --exclude 'index.html' --exclude 'build-info.json' "$ROOT/frontend/dist/" "$SERVER:/opt/jucheng/frontend/dist/"
scp -q "$ROOT/frontend/dist/index.html" "$ROOT/frontend/dist/build-info.json" "$SERVER:$RELEASE_DIR/"
# Normalize the remote static tree too.  Candidate publishers may stage files
# as 0600 even when the local build was readable, which makes nginx return 403.
"${SSH[@]}" 'test -d /opt/jucheng/frontend/dist && chmod 755 /opt/jucheng/frontend /opt/jucheng/frontend/dist && find /opt/jucheng/frontend/dist -type d -exec chmod 755 {} + && find /opt/jucheng/frontend/dist -type f -exec chmod 644 {} +'
# Keep prior hashed assets for already-open browsers; do not replace business volumes or secrets.
"${SSH[@]}" bash -s -- "$REVISION" <<'REMOTE'
set -euo pipefail
cd /opt/jucheng/deploy
previous=$(docker compose exec -T api python -c 'from app.core.config import settings; print(settings.app_revision)' </dev/null)
docker compose --profile build build office-preview
docker compose --profile build build xiaoju-workspace
docker compose build api
bash switch-api.sh "$1" "$previous"
REMOTE
for attempt in $(seq 1 40); do
  if "${SSH[@]}" "curl -fsS --max-time 8 https://juchengcc.com/health" | node -e 'let s="";process.stdin.on("data",c=>s+=c);process.stdin.on("end",()=>{try{const j=JSON.parse(s);process.exit(j.status==="ok" && j.revision===process.argv[1]?0:1)}catch{process.exit(1)}})' "$REVISION"; then
    # Publish the entry page only after the compatible new API is healthy.
    "${SSH[@]}" "cp '$RELEASE_DIR/index.html' /opt/jucheng/frontend/dist/index.html.next && cp '$RELEASE_DIR/build-info.json' /opt/jucheng/frontend/dist/build-info.json.next && chmod 644 /opt/jucheng/frontend/dist/index.html.next /opt/jucheng/frontend/dist/build-info.json.next && mv /opt/jucheng/frontend/dist/build-info.json.next /opt/jucheng/frontend/dist/build-info.json && mv /opt/jucheng/frontend/dist/index.html.next /opt/jucheng/frontend/dist/index.html && chmod 755 /opt/jucheng/frontend /opt/jucheng/frontend/dist && find /opt/jucheng/frontend/dist -type d -exec chmod 755 {} + && find /opt/jucheng/frontend/dist -type f -exec chmod 644 {} +"
    "${SSH[@]}" "curl -fsS --max-time 8 https://juchengcc.com/build-info.json" | node -e 'let s="";process.stdin.on("data",c=>s+=c);process.stdin.on("end",()=>{try{process.exit(JSON.parse(s).revision===process.argv[1]?0:1)}catch{process.exit(1)}})' "$REVISION"
    printf 'Deployed %s; backup %s\n' "$REVISION" "$RELEASE_DIR"
    exit 0
  fi
  sleep 3
done
printf 'Version verification failed. Retained backup: %s\n' "$RELEASE_DIR"
exit 1
