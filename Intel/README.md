# Intel

Market intel pipeline (design: `docs/superpowers/specs/2026-12-13-market-intel-v2-design.md`).
Runs in the native arm64 `miner-intel` container on Celery queues `intel_ingest`, `intel_process` and
`intel_media`.

Tests: `cd Intel/test && PYTHON=/path/to/python ./run.sh [module]` (needs the test Mongo on 127.0.0.1:27028).

## Runtime (container `miner-intel`)

- Image: `Deploy/intel/Dockerfile`, native linux/arm64 from `python:3.12-slim-bookworm`; build context is the
  repository root, limited by `Deploy/intel/Dockerfile.dockerignore`.
- Processes (`Deploy/intel/docker_entry.sh`, children of the entry script, no pidfiles): worker `intel_ingest`
  (concurrency 2; collectors and the health check), worker `intel_process` (concurrency 1, prefetch 1),
  worker `intel_media` (concurrency 1, prefetch 1, low CPU priority, a new process per task; video summaries and
  speech recognition) and this container's own beat
  (`celery --app=intel beat`; intel schedules only, production only). If one exits, the others are stopped
  and the container exits and restarts.
- Schedules: `intel.tasks.build_schedules(settings)` (spec §3.3; cadences from `cadence`/`runtime` settings,
  read when beat starts — restart the container after changing them). Tasks are thin: `run_stage` records
  per-stage health in `intel_state`; placeholders not yet wired to a lane function are skipped silently.
  Every task has Celery soft/hard time limits (`STAGE_TIME_LIMIT_MINUTES`, read at worker start); a stage's
  lease lasts its hard limit. A stored settings override that no longer validates is ignored (stages run on
  the defaults) and mailed once by the health check.
- Health: every `runtime.health_check_minutes`, a stage in `health.stale_minutes` without a successful round
  for longer than its threshold sends one email (`INTEL_MAIL_RECEIVERS`, comma list; unset → log only), and one
  more when it recovers; the pre-market brief and close report alert when their last weekday slot is
  `health.daily_stale_minutes` past without a successful round. A collector round is ok while any source
  works (failed sources are a skipped note; a news feed only after `news.failing_note_hours`). Skipped notes are
  mailed at most once per stage, note and UTC day.
- Logs: `docker logs miner-intel` (stdout, json-file capped at 5 × 20 MB). Beat state: volume `intel-data` →
  `/home/miner/intel/celerybeat-schedule`. Embedding model cache: volume `intel-models` → `/home/miner/models`.
- Environment (in `Deploy/.env`, passed explicitly by `Deploy/compose.yaml`): `MAIL_SENDER`, `MAIL_SENDER_PWD`,
  `INTEL_MAIL_RECEIVERS`, `INTEL_X_ACCOUNTS`, `ANTHROPIC_API_KEY`; `INTEL_QDRANT_URL` is set by compose.
- Both services are in compose profile `intel`. `Deploy/deploy.sh` deploys them in a separate step: when
  it fails, the other services are still updated and the script ends with an error. Deploy them alone, any time:
  `cd Deploy && docker compose --env-file "$MINER_ENV" --profile intel up -d --build --no-deps intel qdrant`,
  then `docker builder prune -af` and `docker exec miner-redis df -h /`.
