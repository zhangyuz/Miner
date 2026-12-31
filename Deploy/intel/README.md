# miner-intel operations

`miner-intel` runs three Celery workers and its own beat (`docker_entry.sh`). The `intel_process`
worker child holds the embedding model: about 2 GB while it loads, about 1.6 GB after. The `intel_media`
worker loads the speech model for one video at a time, up to about 2 GB more, and ends its process
afterwards. The container's limit is 5.5 GB.

## First deploy

1. **Environment** (`$MINER_ENV`, names in `Deploy/.env.example`): set `ANTHROPIC_API_KEY`,
   `INTEL_MAIL_RECEIVERS` (comma separated; without it alerts, briefs and health notes only reach the
   log) and, for X, `INTEL_X_ACCOUNTS` wrapped in single quotes (`deploy.sh` sources the file).
2. **Spend limit**: give intel its own Anthropic API key in its own workspace and set a monthly
   spend limit there in the Anthropic Console. The daily USD caps (`LlmCaps` in `intel/config/defaults.py`) are booked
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

   Feeds of one site that have an interval of their own take turns, one a round. Such a feed is asked less and
   less often while its site refuses it, down to once an hour, and at its own interval again after the first answer.

   The posts of an X list are news unless the list has another desk. The views of `traders`, `macro` and
   `influencers` get a section each in every mail and are counted together in 市场热点; they do not count for the heat
   of an event. A list keeps its desk after it is turned off:

   ```bash
   docker exec miner-intel python -m intel.sources desk xlist:<list id> traders   # news, macro, influencers, traders
   ```

5. **Prune the build cache**: the intel image (onnxruntime, yt-dlp) is large and the Docker VM disk
   has filled up after deploys before (ENOSPC stopped RabbitMQ and Redis). After every deploy:

   ```bash
   docker builder prune -f
   docker system df
   ```

## Container logs

The shared `logging` block of `compose.yaml` keeps every container's log below 100 MB. A changed block reaches a
container only when it is recreated: the first full deploy after the change recreates MongoDB, Redis and RabbitMQ too
(a short stop, their old logs are gone), so keep it out of the evening chain (17:00 to about 20:45 ET).

## Going back to an older image

Images up to `97be92c2b12c` reject documents with fields they do not know. Stop `miner-intel` first (it writes them
all the time), then change the documents, then start the older image:

| To | In | Do |
|---|---|---|
| `97be92c2b12c` or older | `intel_story` | `$unset` `discover_after` |
| `709f96489b` or older | `intel_youtube` | set `status: 'to_listen'` to `'pending'`; `$unset` `summary_points`, `summary_views`, `summarized_at`, `summary_attempts`, `listen_attempts`, `listen_refused_at` |
| `b0a518502d` or older | `intel_source` | `$unset` `fetch_minutes`, `stale_hours`, `podcast_url` |

## Videos without subtitles

A new video is asked for once an hour. One still without subtitles about 3 hours after its publication is listened
to: `yt-dlp` downloads the audio track only (needs `deno`, in the image), Whisper `small` writes down what is said (no
API, 7 to 11 minutes for a 20 minute video), and the audio is deleted. The first video downloads the model (about 480 MB) into the volume
`intel-models`. `SpeechCfg.enabled = False` in `intel/config/defaults.py` switches it off.

A video that gets no transcript this way (longer than 2 hours, nobody speaks, three failed attempts) waits for
subtitles again, and is given up like any other video a day after its publication.

Where a channel also publishes a podcast, the episode with a like title is heard in place of the YouTube audio, also
while YouTube refuses: `python -m intel.sources add-youtube <channel id> --podcast <feed>`.

After a refusal YouTube is left alone for 2 hours, and a health mail follows once it has failed for 3 hours in a row.
YouTube's terms do not allow downloads; if the refusals stay, switch speech recognition off.

## Discord (optional)

Without `INTEL_DISCORD_BOT_TOKEN` everything below is off. Use a **new** application, not the Kell bot: two
programs must not share one bot's slash commands.

1. In the Discord developer portal create an application, add a bot, copy its token to
   `INTEL_DISCORD_BOT_TOKEN`. No privileged intents are needed. Turn **Public Bot** off.
2. Invite it to a private server with the scopes `bot` and `applications.commands` and the permissions View
   Channels and Send Messages.
3. Make the channels (简报, youtube, 主题, 预警), turn on Developer Mode in Discord and copy the ids:
   the server's to `INTEL_DISCORD_GUILD_ID`, the channels' to
   `INTEL_DISCORD_CHANNELS=brief=<id>,youtube=<id>,themes=<id>,calls=<id>`.
4. Recreate the container. The log says `Discord bot is off (exit 2)` when a value or the token is wrong; the
   `discord_posts` stage then also reports an error through the health mail.

Every member of the server can read with `/brief /themes /theme /ticker /search /calls`; `/source` needs the
Manage Server permission. A wrong token stops the bot until the container is recreated; any other failure is
retried every two minutes. Collection and email never depend on Discord.

## Running intel CLIs

Never `docker exec` a CLI that loads the embedding model (for example
`python -m intel.rebuild_vectors`) into `miner-intel`: a second model beside the process
worker exceeds the memory limit and the kernel kills a worker. Run it as a one-off container of the
same image, with the service's environment and volumes, from `Deploy/`:

```bash
docker compose --env-file "$MINER_ENV" --profile intel run --rm --no-deps \
    --entrypoint python intel -m intel.rebuild_vectors --yes
```

`--entrypoint python` is required: the image's entry script ignores arguments and would start a
second set of workers and a second beat. `--no-deps` leaves the running services alone; Mongo,
RabbitMQ and Qdrant must already be up. The one-off gets the environment and the volumes of the service, so it reads
the model files the worker already downloaded.

Read-only CLIs that do not load the model (`python -m intel.sources ...`) may use `docker exec`.

## Persistent paths

| Path | Volume | What |
|---|---|---|
| `/home/miner/intel/celerybeat-schedule` | intel-data | beat state |
| `/home/miner/intel/x_accounts.db` | intel-data | twscrape account pool (`INTEL_X_POOL_DB`) |
| `/home/miner/models/fastembed` | intel-models | embedding model files (`INTEL_EMBED_CACHE_DIR`) |
| `/home/miner/backups` | `~/miner-data/backups/intel` on the host | a copy of all `intel_*` collections every night (07:00 UTC) |

The backup keeps the newest 14 nights and the first night of every month, and is read back before it replaces anything.
Each file is the BSON of one collection, so one night is restored with
`mongorestore --gzip --db mongogo --collection intel_item <night>/intel_item.bson.gz` (one call per collection).

`mirror_backups.py` copies new nights to the external disk and lists the nights of that disk in the file `mirrored` of
the backup folder; the backup stage mails a note when a night has waited two days. A night that is backed up again is
not copied again, and one with a wrong date (the clock was off) has to be removed by hand on both sides. A LaunchAgent
on the host runs the script at 03:30 and 12:30 through a small app, because macOS grants access to a removable disk per
app.

## Pictures

Every ten minutes the pictures of new posts (never videos) are saved in their original size under
`~/miner-data/backups/intel/pictures/<UTC day>/<sha256>.<type>`; `intel_download` holds one row per address with the
path or the reason why there is no picture. `mirror_backups.py` packs them into
`/Volumes/Data/miner/pictures/<UTC day>_<time of the move>.tar`, reads the pack back from the disk and only then deletes
them here. A picture whose content does not match its name is left here, a pack is never replaced, and only one run works
at a time. Without the disk the pictures stay; the stage mails a note when one has waited two days.

## Linked pages

The text of public pages behind the links of posts and news entries goes into `intel_original` (part `page`, id
`page:<address>`). `intel_download` keeps the reason when there is none: `robots.txt`, `paywall` (the page says that it is
not free), a refusal such as `403`, or no article text. Nothing is done to get around a refusal, and the links to a site
that refused three pages wait for a day. Addresses come from strangers, so only public IPv4 addresses on ports 80 and
443 are called, checked again at every redirect. Posts and videos (X, YouTube and the like) are not read as pages.

## Budget of the Claude API

`Llm` in `intel/config/defaults.py`: a daily cap for each purpose and 100 USD a month for all of them (New York time).
Mails tell when 80% and 100% are spent; at the cap no model is asked until the next month.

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
