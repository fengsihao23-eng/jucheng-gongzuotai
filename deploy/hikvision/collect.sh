#!/usr/bin/env bash
set -euo pipefail
umask 077

exec 9>/run/jucheng-hikvision/collector.lock
flock -n 9 || exit 0
result=$(mktemp /run/jucheng-hikvision/patrol.XXXXXX.json)
trap 'unlink "$result"' EXIT

docker run --rm -i --init --name jucheng-hikvision-poll --network host \
  --memory 1g --pids-limit 180 --shm-size 256m --cap-drop ALL --security-opt no-new-privileges \
  --mount type=bind,src=/var/lib/jucheng-hikvision/session,dst=/state \
  jucheng-hikvision-collector:local </etc/jucheng-hikvision/portal.json >"$result"
docker compose exec -T api python -m scripts.hikvision_patrol collect <"$result"
