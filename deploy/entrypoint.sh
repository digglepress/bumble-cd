#!/bin/sh
# Runs before both the web process and the Huey worker.
set -eu

if [ -z "${BUMBLECD_DATA_DIR:-}" ]; then
    export BUMBLECD_DATA_DIR="${WAGGLE_DATA_DIR:-/var/lib/bumblecd}"
fi

if [ "${BUMBLECD_SKIP_MIGRATE:-${WAGGLE_SKIP_MIGRATE:-0}}" != "1" ]; then
    # Lower the priority of startup work only. Gunicorn keeps normal priority.
    startup() {
        nice -n 15 ionice -t -c 2 -n 7 python manage.py "$@"
    }
    echo "==> migrating"
    startup migrate --noinput
    echo "==> collecting static files"
    startup collectstatic --noinput
    echo "==> reconciling servers with the swarm"
    startup sync_cluster || true
fi

exec "$@"
