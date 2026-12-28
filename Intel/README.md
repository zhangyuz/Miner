# Intel

Collects market news from X lists, RSS feeds, YouTube and GDELT, groups it into stories and themes, scores the themes
and sends alerts and briefs. Design: `docs/superpowers/specs/2026-12-13-market-intel-v2-design.md`.
Operations: `Deploy/intel/README.md`.

| Package | What |
|---|---|
| `contracts`, `config`, `store` | documents, settings (code, not database), access to Mongo and Qdrant |
| `ingest`, `sources` | collectors, and the sources they read |
| `llm`, `process` | Claude client with daily caps; tickers, embedding, annotation, stories, breaking news |
| `themes`, `scoring` | themes of stories; attention, price confirmation, scores, calls |
| `deliver`, `health` | breaking mails, hourly digests, briefs, Discord; watch over the stages |
| `evaluate` | replay of the theme scores over GDELT history |
| `tasks`, `runtime` | Celery tasks and schedules |

A package imports only from the ones above it; `test/test_architecture.py` has the exact layers and the size limits.

## Runtime

The container `miner-intel` runs three workers and its own beat (`Deploy/intel/docker_entry.sh`). Every stage takes a
lease for its time limit and records its health in `intel_state`. The health round (every 10 minutes) mails once when a
stage has had no success for too long, once when it recovers, and at most five skip notes per stage and day; the rest is
in `docker logs miner-intel`.

## Tests

```bash
docker run -d --name miner-intel-test-mongo --memory 2560m --memory-swap 2560m --tmpfs /data/db:size=1500m \
    -p 127.0.0.1:27029:27017 mongo:8.0.5 mongod --bind_ip_all --syncdelay 2 --wiredTigerCacheSizeGB 0.5 \
    --wiredTigerEngineConfigString "file_manager=(close_idle_time=5,close_scan_interval=2,close_handle_minimum=50)"
docker run -d --name miner-intel-test-qdrant --tmpfs /qdrant/storage:size=1g -p 127.0.0.1:6343:6333 qdrant/qdrant:v1.20.3
cd Intel/test && INTEL_TEST_MONGO_URI=mongodb://127.0.0.1:27029 PYTHON=/path/to/python ./run.sh [module]
```
