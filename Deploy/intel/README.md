# miner-intel operations

`miner-intel` runs three Celery workers and its own beat (`docker_entry.sh`). The `intel_process`
worker child holds the embedding model: about 2 GB while it loads, about 1.6 GB after, inside the
container's 3.5 GB limit. There is room for **one** model per container.

## First deploy

1. **Environment** (`$MINER_ENV`, names in `Deploy/.env.example`): set `ANTHROPIC_API_KEY`,
   `INTEL_MAIL_RECEIVERS` (comma separated; without it alerts, briefs and health notes only reach the
   log) and, for X, `INTEL_X_ACCOUNTS` wrapped in single quotes (`deploy.sh` sources the file).
2. **Spend limit**: give intel its own Anthropic API key in its own workspace and set a monthly
   spend limit there in the Anthropic Console. The daily USD caps in `llm.daily_usd_caps` are booked
   by the pipeline itself; the provider-side spend limit is the backstop if they are ever wrong.
3. **Deploy** intel and Qdrant (see `deploy.sh`), then check both run: `docker ps --filter name=miner-`.
4. **Seed sources**: with no sources every collector reports an ok round, so health stays green while
   nothing is collected. `intel.sources` loads no model, so `docker exec` is fine:

   ```bash
   docker exec miner-intel python -m intel.sources seed                 # default RSS feeds
   docker exec miner-intel python -m intel.sources add-xlist <list id> --name "<name>"
   docker exec miner-intel python -m intel.sources add-youtube <UC... id or @handle> --name "<name>"
   docker exec miner-intel python -m intel.sources list
   ```

   `seed` adds the default feeds that are missing and never changes a stored source. A feed is asked in every news
   round (5 minutes) and counts as failed after 96 hours without a newer entry, unless it has its own values:

   ```bash
   docker exec miner-intel python -m intel.sources fetch-every rss:<slug> 15    # minutes, or "default"
   docker exec miner-intel python -m intel.sources stale-after rss:<slug> 336   # hours, or "default"
   ```

   An image built before these settings (`b0a518502d`) cannot read a source that has them. Before going back to it,
   `$unset` `fetch_minutes` and `stale_hours` in every document of `intel_source`.

5. **Prune the build cache**: the intel image (onnxruntime, yt-dlp) is large and the Docker VM disk
   has filled up after deploys before (ENOSPC stopped RabbitMQ and Redis). After every deploy:

   ```bash
   docker builder prune -f
   docker system df
   ```

## Discord (optional)

Without `INTEL_DISCORD_BOT_TOKEN` everything below is off. Use a **new** application, not the Kell bot: two
programs must not share one bot's slash commands.

1. In the Discord developer portal create an application, add a bot, copy its token to
   `INTEL_DISCORD_BOT_TOKEN`. No privileged intents are needed. Turn **Public Bot** off.
2. Invite it to a private server with the scopes `bot` and `applications.commands` and the permissions View
   Channels and Send Messages.
3. Make the channels (突发, 简报, youtube, 主题, 预警), turn on Developer Mode in Discord and copy the ids:
   the server's to `INTEL_DISCORD_GUILD_ID`, the channels' to
   `INTEL_DISCORD_CHANNELS=breaking=<id>,brief=<id>,youtube=<id>,themes=<id>,calls=<id>`.
4. Recreate the container. The log says `Discord bot is off (exit 2)` when a value or the token is wrong; the
   `discord_posts` stage then also reports an error through the health mail.

Every member of the server can read with `/brief /themes /theme /ticker /search /calls`; `/source` needs the
Manage Server permission. A wrong token stops the bot until the container is recreated; any other failure is
retried every two minutes. Collection and email never depend on Discord.

## Running intel CLIs

Never `docker exec` a CLI that loads the embedding model (for example
`python -m intel.store.rebuild_vectors`) into `miner-intel`: a second model beside the process
worker exceeds the memory limit and the kernel kills a worker. Run it as a one-off container of the
same image, with the service's environment and volumes, from `Deploy/`:

```bash
docker compose --env-file "$MINER_ENV" --profile intel run --rm --no-deps \
    --entrypoint python intel -m intel.store.rebuild_vectors --yes
```

`--entrypoint python` is required: the image's entry script ignores arguments and would start a
second set of workers and a second beat. `--no-deps` leaves the running services alone; Mongo,
RabbitMQ and Qdrant must already be up. The one-off gets the same env as the service
(`INTEL_QDRANT_URL`, `INTEL_EMBED_CACHE_DIR`, `INTEL_GDELT_CACHE_DIR`, `INTEL_X_POOL_DB`, ...) and
the same volumes, so it reads the model files the worker already downloaded, provided the CLI
resolves its settings with `intel.tasks._env.with_env_paths` (stage tasks always do).

Read-only CLIs that do not load the model (`python -m intel.sources ...`) may use `docker exec`.

## Persistent paths

| Path | Volume | What |
|---|---|---|
| `/home/miner/intel/celerybeat-schedule` | intel-data | beat state |
| `/home/miner/intel/x_accounts.db` | intel-data | twscrape account pool (`INTEL_X_POOL_DB`) |
| `/home/miner/intel/gdelt` | intel-data | GDELT response cache (`INTEL_GDELT_CACHE_DIR`) |
| `/home/miner/models/fastembed` | intel-models | embedding model files (`INTEL_EMBED_CACHE_DIR`) |

## Reaching Qdrant

Qdrant has no API key, so it is not published on the host (any local process or a DNS-rebinding web
page could otherwise delete collections). It answers only on the compose network as
`http://miner-qdrant:6333`. To look at it:

```bash
# from the intel container (has qdrant-client; does not load the model)
docker exec miner-intel python -c \
    "from qdrant_client import QdrantClient; c = QdrantClient(url='http://miner-qdrant:6333'); print(c.get_collections()); print(c.get_aliases())"

# or a temporary loopback port-forward for the web UI / REST (stop it when done)
docker run --rm -p 127.0.0.1:6333:6333 --network miner_default alpine/socat \
    TCP-LISTEN:6333,fork,reuseaddr TCP:miner-qdrant:6333
```

The network is `<project>_default` (`miner_default` for `--project-name miner`); check with
`docker network ls`.
