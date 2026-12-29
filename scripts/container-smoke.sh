#!/usr/bin/env bash
set -euo pipefail

# Runs IMAGE as compose.yaml does and checks it, again once the container is
# recreated from the volume it left, and once it takes over the last release's.
# DOCKER_DEFAULT_PLATFORM picks another architecture than the host's.
if [ $# -lt 1 ]; then
    echo "Usage: $0 IMAGE [VERSION]" >&2
    exit 2
fi
cd "$(dirname "$0")/.."
export SMOKE_IMAGE=$1
compose() {
    docker compose --project-name "overture-smoke-$$" \
        --file compose.yaml --file scripts/container-smoke.yaml "$@"
}
start() { compose up --detach --wait --wait-timeout 180 --force-recreate; }
smoke() { compose exec -T overture python - "$@" < scripts/container_smoke.py; }

trap 'status=$?; [ "$status" -eq 0 ] || compose logs; compose down --volumes; exit "$status"' EXIT
start
compose exec -T overture overture check
# Another container reaches it by name, as a host would.
compose run --rm --entrypoint python overture \
    -c "import urllib.request; urllib.request.urlopen('http://overture:5885/api/ready')"
smoke --set-tab themes ${2:+--expected-version "$2"}
start
smoke --expected-tab themes

compose down --volumes
SMOKE_IMAGE=ghcr.io/autogitr/overture:0 start
compose exec -T overture python -c "
import sqlite3
with sqlite3.connect('/config/overture.db') as database:
    database.execute(\"UPDATE app_settings SET workflow = 'themes'\")
"
start
smoke --expected-tab themes
