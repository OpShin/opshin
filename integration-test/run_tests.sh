#!/bin/bash
# Starts a fresh devnet, sets it up and runs the integration tests against it.
# Extra arguments are passed to pytest. Set KEEP_DEVNET=1 to keep the devnet running afterwards.
set -euo pipefail
cd "$(dirname "$0")"
export COMPOSE_FILE="$PWD/docker-compose.yml"

export DEVNET_UID DEVNET_GID
DEVNET_UID=$(id -u)
DEVNET_GID=$(id -g)
OGMIOS_PORT=${OGMIOS_PORT:-1337}

docker compose down --volumes --remove-orphans
rm -rf devnet
mkdir devnet
docker compose up -d
if [ "${KEEP_DEVNET:-}" != "1" ]; then
  # keep the exit code of the tests
  trap 'rc=$?; docker compose down --volumes --remove-orphans; exit $rc' EXIT
fi

echo "Waiting for ogmios to connect to the node"
for i in $(seq 1 120); do
  if curl -s "http://localhost:$OGMIOS_PORT/health" \
      | python3 -c 'import json, sys; h = json.load(sys.stdin); sys.exit(h["connectionStatus"] != "connected" or h["currentEra"] != "conway")' 2>/dev/null; then
    break
  fi
  if [ "$i" = 120 ]; then
    docker compose logs --tail 50
    echo "ogmios did not connect" >&2
    exit 1
  fi
  sleep 1
done

docker compose exec -T cardano-node bash /code/setup_governance.sh

cd ..
OGMIOS_PORT=$OGMIOS_PORT uv run pytest -v integration-test/test "$@"
