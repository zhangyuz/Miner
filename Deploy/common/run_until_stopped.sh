#!/bin/bash
# The last step of an entry script, with exec: PID 1 is the parent of the detached celery processes.

stop_celery() {
    trap - TERM INT
    pkill -TERM -P $$ -f 'celery --app'
    while pgrep -P $$ -f 'celery --app' > /dev/null; do
        sleep 1
    done
    exit 0
}
trap stop_celery TERM INT

tail -f /dev/null &
wait $!
