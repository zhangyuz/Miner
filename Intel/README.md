# Intel

Market intel pipeline (design: `docs/superpowers/specs/2026-12-13-market-intel-v2-design.md`).
Runs in the native arm64 `miner-intel` container on Celery queues `intel_ingest` and `intel_process`.

Tests: `cd Intel/test && PYTHON=/path/to/python ./run.sh [module]` (needs the test Mongo on 127.0.0.1:27028).
