#!/bin/bash -l
set -x
set -e

MY_DIR=$(realpath $(dirname $0))

# Source NVM so gemini CLI is on PATH for Celery workers
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"

# Pre-configure Gemini CLI for headless/non-interactive mode
mkdir -p "$HOME/.gemini"
# Tracing (set -x) would print the key into the container log; pause it here.
{ set +x; } 2>/dev/null
if [ -n "$GEMINI_API_KEY" ]; then
    cat > "$HOME/.gemini/.env" <<EOF
GEMINI_API_KEY=${GEMINI_API_KEY}
EOF
    echo "Gemini CLI configured with API key"
else
    echo "WARNING: GEMINI_API_KEY not set — Gemini CLI tasks will fail"
fi
set -x
cat > "$HOME/.gemini/settings.json" <<'SETTINGS'
{
  "general": {
    "disableAutoUpdate": true,
    "disableUpdateNag": true
  },
  "privacy": {
    "usageStatisticsEnabled": false
  }
}
SETTINGS

# $MY_DIR/run_socks5_proxy.sh &

# start flower for celery monitoring, you can view it from http://host/flower
# celery --broker=amqp://miner:12qw@rabbitmq:5672 --result-backend=redis://miner:12qw@redis/0 flower --port=6666 --auto_refresh=True --url_prefix=flower --broker_api=http://admin:12qw@rabbitmq:15672/api &

touch ~/.miner-worker.log
# Wait for RabbitMQ to be ready before starting worker
echo "Waiting for RabbitMQ to be ready..."
trap 'exit 0' TERM INT
until nc -z rabbitmq 5672; do
    echo "RabbitMQ not ready, waiting 5 seconds..."
    sleep 5
done
trap - TERM INT
echo "RabbitMQ is ready, starting beat and worker..."
touch ~/.miner-beat.log
celery --app=maintainer beat --loglevel INFO --detach --logfile ~/.miner-beat.log
celery --app=maintainer worker --loglevel INFO --detach --logfile ~/.miner-worker.log -Q maintainer --concurrency=2

exec /miner_release/run_until_stopped.sh
