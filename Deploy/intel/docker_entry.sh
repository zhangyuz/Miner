#!/bin/bash
# miner-intel processes (spec §3.2):
#   worker intel_ingest   collectors, short tasks, concurrency 2
#   worker intel_process  embedding, clustering, LLM, scoring, health check, concurrency 1
#   beat                  this container's own beat; it schedules intel tasks only
# If any of them dies the script exits, so `restart: unless-stopped` restarts the container
# (the health check runs inside intel_process and cannot report its own worker's death).
set -euo pipefail

DATA_DIR=$HOME/intel
mkdir -p "$DATA_DIR" "$FASTEMBED_CACHE_PATH" "$HF_HOME"
PIDS=(/tmp/intel-ingest.pid /tmp/intel-process.pid /tmp/intel-beat.pid)

echo "Waiting for RabbitMQ ..."
until nc -z rabbitmq 5672; do
    sleep 5
done

celery --app=intel worker -Q intel_ingest --concurrency=2 --hostname=intel-ingest@miner-intel \
    --loglevel INFO --logfile "$DATA_DIR/ingest.log" --pidfile /tmp/intel-ingest.pid --detach
celery --app=intel worker -Q intel_process --concurrency=1 --hostname=intel-process@miner-intel \
    --loglevel INFO --logfile "$DATA_DIR/process.log" --pidfile /tmp/intel-process.pid --detach
celery --app=intel beat --loglevel INFO --schedule "$DATA_DIR/celerybeat-schedule" \
    --logfile "$DATA_DIR/beat.log" --pidfile /tmp/intel-beat.pid --detach

stop_all() {
    echo "Stopping intel workers and beat ..."
    for f in "${PIDS[@]}"; do
        [ -f "$f" ] && kill -TERM "$(cat "$f")" 2>/dev/null || true
    done
    for _ in $(seq 1 50); do
        alive=0
        for f in "${PIDS[@]}"; do
            [ -f "$f" ] && kill -0 "$(cat "$f")" 2>/dev/null && alive=1
        done
        [ "$alive" = 0 ] && exit 0
        sleep 1
    done
    exit 0
}
trap stop_all TERM INT

sleep 10
while true; do
    for f in "${PIDS[@]}"; do
        if ! { [ -f "$f" ] && kill -0 "$(cat "$f")" 2>/dev/null; }; then
            echo "$(basename "$f" .pid) is not running; exiting so the container restarts"
            exit 1
        fi
    done
    sleep 30 &
    wait $! || true
done
