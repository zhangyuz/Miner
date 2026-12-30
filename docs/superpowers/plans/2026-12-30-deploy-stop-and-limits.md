# Containers that stop in time and cannot take all the memory

Approved by the owner on 2026-12-30 (item 5 of the open list). Risk: high, because it changes how production starts.

- [x] **Stop.** `ENTRYPOINT` in shell form made `/bin/sh -c` PID 1, which ignores TERM, so minerservice, maintainer and
      browserscraper were killed when the time was up, with their running task. The entry script is PID 1 now and ends in
      `Deploy/common/run_until_stopped.sh`: TERM goes to the main processes of celery only, a running task ends, and the
      container ends with it. `stop_grace_period` is 60 seconds; what takes longer is killed as before.
      Tried with a real worker and beat in a container without a network: the task of 8 seconds finished.
- [x] **Virtual screen.** browserscraper starts Xvfb itself, because `xvfb-run` does not pass the signal on. Chrome opens
      on it after a start and after a restart. Without a screen the container ends and starts again.
- [x] A stop while a script still waits for RabbitMQ ends it within five seconds. MongoDB, redis, RabbitMQ and Qdrant get 60 seconds
      too: the default of this Docker is one second.
- [x] **Memory.** redis 256 MB (peak 27), rabbitmq 1 GB (peak 332) and maintainer 3 GB (peak 1.5 GB) had no limit; the
      peaks are of four hours without the daily chain and are read again after one. RabbitMQ 3.12 does not see the limit
      of its container, so its settings name it: it blocks publishers above 600 MB. Docker itself is limited to 12 GB.
- [x] **Logs.** The limit of 100 MB is in `compose.yaml` since 2026-12-28; five containers get it when they are recreated.
- [x] The volume `miner-dev` pointed at the source folder and was used by no service: no longer declared.
- [x] The web API writes the reason into its log when it answers 503 because of the database.
- [x] From the review of intel-small-fixes: ASX is a share again, one dead condition less, and the basket test covers
      the exact number of stories.
- [ ] Independent review, full suites, merge, push.
- [ ] Update of the containers, outside 17:00 ET to the end of the daily chain.
