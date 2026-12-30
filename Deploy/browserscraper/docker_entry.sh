#!/bin/bash -l
set -x
set -e

MY_DIR=$(realpath $(dirname $0))

# $MY_DIR/run_socks5_proxy.sh &

rm -f /tmp/.X99-lock /tmp/.X11-unix/X99  # left behind by a stopped container
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp &
SCREEN=$!
export DISPLAY=:99
for _ in {1..60}; do
    [ ! -e /tmp/.X11-unix/X99 ] || break
    kill -0 $SCREEN
    sleep 1
done
[ -e /tmp/.X11-unix/X99 ]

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
echo "RabbitMQ is ready, starting worker..."
celery --app=browserscraper worker --loglevel INFO --detach --logfile ~/.miner-worker.log -Q browserscraper --hostname=celery@miner-browserscraper --concurrency=2
# to avoid duplicate beat task registration,
# beat task registration is done by minerservce,
# so we don't need to start it here
# touch ~/.miner-beat.log
# celery --app=browserscraper beat --loglevel INFO --detach --logfile ~/.miner-beat.log

exec /miner_release/run_until_stopped.sh
