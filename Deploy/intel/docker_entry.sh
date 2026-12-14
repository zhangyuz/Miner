#!/bin/bash
# miner-intel processes (spec §3.2), all children of this script, logging to the container's
# stdout/stderr (size-capped by the compose logging options):
#   worker intel_ingest   collectors, short tasks, health check, concurrency 2
#   worker intel_process  embedding, clustering, LLM, scoring, concurrency 1
#   beat                  this container's own beat; it schedules intel tasks only
# No --detach and no pidfiles: the script knows its children's pids directly, so nothing stale
# survives a restart. If any child exits, the others are stopped and the script exits 1, so
# `restart: unless-stopped` restarts the container (the health check runs in this container
# and cannot report its death).
set -uo pipefail

PIDS=()
STOP_WAIT_S=50

stop_all() {
    local code=$1
    trap - TERM INT
    echo "Stopping intel processes (${PIDS[*]:-none}) ..."
    [ ${#PIDS[@]} -gt 0 ] && kill -TERM "${PIDS[@]}" 2>/dev/null
    for _ in $(seq 1 "$STOP_WAIT_S"); do
        alive=0
        for pid in "${PIDS[@]}"; do
            kill -0 "$pid" 2>/dev/null && alive=1
        done
        [ "$alive" = 0 ] && exit "$code"
        sleep 1
    done
    echo "Still running after ${STOP_WAIT_S}s; killing"
    [ ${#PIDS[@]} -gt 0 ] && kill -KILL "${PIDS[@]}" 2>/dev/null
    exit "$code"
}
trap 'stop_all 0' TERM INT

DATA_DIR=$HOME/intel
mkdir -p "$DATA_DIR" "$FASTEMBED_CACHE_PATH" "$HF_HOME" \
    ${INTEL_EMBED_CACHE_DIR:+"$INTEL_EMBED_CACHE_DIR"} ${INTEL_GDELT_CACHE_DIR:+"$INTEL_GDELT_CACHE_DIR"}

echo "Waiting for RabbitMQ ..."
until nc -z rabbitmq 5672; do
    sleep 5 &
    wait $!
done

celery --app=intel worker -Q intel_ingest --concurrency=2 --hostname=intel-ingest@miner-intel \
    --loglevel INFO &
PIDS+=($!)
celery --app=intel worker -Q intel_process --concurrency=1 --prefetch-multiplier=1 \
    --hostname=intel-process@miner-intel --loglevel INFO &
PIDS+=($!)
celery --app=intel beat --loglevel INFO --schedule "$DATA_DIR/celerybeat-schedule" &
PIDS+=($!)

# Returns as soon as any child exits (or a signal runs the trap first).
wait -n "${PIDS[@]}"
echo "An intel process exited (status $?); stopping the others"
stop_all 1
