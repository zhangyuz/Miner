# Miner

[![Build and Deploy StkGuru](https://github.com/zhangyuz/Miner/actions/workflows/node.js.yml/badge.svg)](https://github.com/zhangyuz/Miner/actions/workflows/node.js.yml)[![Codacy Security Scan](https://github.com/zhangyuz/Miner/actions/workflows/codacy.yml/badge.svg)](https://github.com/zhangyuz/Miner/actions/workflows/codacy.yml)

Miner is a modular, Dockerized platform for collecting, processing, and serving financial market data, with a focus on US equities and market breadth analytics. It is designed for easy deployment, automation, and extensibility, supporting both research and production use cases.

## Project Structure

- **BrowserScraper**: Scrapes market valuation data (e.g., P/E ratios) from web sources and updates the database automatically via Celery tasks.
- **DataMiner**: Core data ingestion and management for US stock market data, including tickers, daily info, financials, and indicators. Integrates with Yahoo Finance, iShares, and more.
- **Detonator**: Shared utilities for logging, configuration, database connections, and other infrastructure needs.
- **MinerService**: FastAPI-based web service exposing REST and WebSocket APIs for data updates, queries, and analytics. In production it also emails intraday Vegas tunnel signals (see [Vegas Tunnel Signal Emails](#vegas-tunnel-signal-emails)).
- **MinerWorkers**: Celery worker setup and configuration for distributed task execution.
- **MarketBreadth**: Calculates and stores market breadth indicators (e.g., % of stocks above SMA) by sector and index.
- **MinerTrader**: Interactive Brokers integration for trading and market data access using Nautilus Trader framework.
- **Maintainer**: Handles maintenance tasks and GitHub integration.
- **MinerMCP**: Read-only [MCP](https://modelcontextprotocol.io) server exposing index constituents and OHLCV bars with indicators to AI agents (see [Market Data MCP Server](#market-data-mcp-server)).
- **Research**: Studies on stored data (momentum, Kell rules, point-in-time panels, replay of the intel scores). No service installs it.
- **StkGuru**: React-based frontend application for visualizing financial market data with interactive charts.
- **Deploy**: Docker and deployment scripts/configuration for all services.
- **Misc**: Utility scripts for maintenance, backup, and data correction.

## Quick Start

1. **Clone the repository**
2. **Install Docker & Docker Compose**
   - All code is developed and tested on macOS, but should work on any Unix-like system with Docker/Docker Compose
   - You should have docker and docker compose installed (Docker/DockerDesktop/OrbStack, etc.)
3. **Create the environment file** `Deploy/.env` (git-ignored). Required variables:
   `GITHUB_TOKEN`, `RUNTIME_ENV` (`PROD`, `TEST` or `DEV`), `MINER_ROOT` (persistent data dir),
   `MAIL_SENDER`, `MAIL_SENDER_PWD` (Gmail app password), `MAIL_RECEIVERS` (comma separated),
   `GIT_USER_NAME`, `GIT_USER_EMAIL`, `MCP_AUTH_TOKEN` (≥ 32 chars) and `MCP_CURSOR_HMAC_SECRET`
   (unpadded base64url of 32 random bytes) for MinerMCP. Optional: `GEMINI_API_KEY`, the Discord settings, and the
   `TWS_*` / `SSH_*` settings for the IB gateway.
4. **Deploy with one command** (from the repository root):

```bash
MINER_ENV=./Deploy/.env ./Deploy/deploy.sh
```

`deploy.sh` is a bash script (run it directly or with `bash`, not `sh`). It copies the packages into
per-image release directories, rebuilds `miner-base` when `Deploy/base/Dockerfile.base` changes, builds the
trading images, then runs `docker compose --project-name miner up --build -d`, which rebuilds and restarts
the default services. Secrets are never echoed; the script only reports whether each one is set.

## Docker Compose Services

All ports are bound to `127.0.0.1` only.

| Service | Purpose | Host ports |
|---|---|---|
| **mongodb** | MongoDB 8.0.5 for persistent data storage | 27017 |
| **redis** | Redis for Celery results, quotes and pub/sub | 6379 |
| **rabbitmq** | RabbitMQ Celery broker (management UI on 15672) | 5672, 15672 |
| **browserscraper** | Scrapes market valuation data | 8002 |
| **maintainer** | Maintenance tasks and GitHub integration | — |
| **miner** | Main API and background services (FastAPI, Celery, Flower) behind nginx | 3080 (HTTP), 6666, 8001, 2222 |
| **stkguru** | StkGuru frontend; proxies `/api/` and `/ws/` to `miner` | 80 |
| **mcp** | MinerMCP read-only market-data MCP server (Streamable HTTP at `/mcp`, bearer token) | 8765 |
| **ib-gateway**, **trader** | Interactive Brokers gateway and MinerTrader. Compose profile `trading`: built by `deploy.sh`, not started by default (`docker compose --profile trading up -d` to run) | 4001, 4002, 5900 |

## API Usage

- `http://localhost:3080/docs` — interactive API documentation (Swagger UI); the authoritative endpoint list
- `http://localhost:3080/flower` — monitor Celery tasks
- `http://localhost/` — StkGuru frontend (`http://localhost/api/...` and `ws://localhost/ws/...` reach the same API)

All REST endpoints live under `/api/v1`.

### Main API Endpoints

#### Task Endpoints (`/api/v1/tasks`)
- `POST /update_us_trade_calendar` — Update US trade calendar
- `POST /update_spx_tickers_info`, `/update_iwd_tickers_info`, `/update_iwf_tickers_info`, `/update_iwm_tickers_info` — Update index tickers info
- `POST /update_spx_tickers_daily_info`, `/update_iwd_tickers_daily_info`, `/update_iwf_tickers_daily_info`, `/update_iwm_tickers_daily_info` — Update daily info for tickers
- `POST /update_tickers_daily_info` — Update daily info for a list of tickers
- `POST /update_spx_intraday_bars`, `/update_ndx_intraday_bars` — Update intraday bars
- `POST /update_spx_daily_ma`, `/update_iw_daily_ma` — Update moving averages
- `POST /update_market_pe` — Update market PE ratios
- `POST /update_spx_market_breadth` — Update market breadth for SPX
- `POST /update_wedge_pop_for_index` — Update wedge pop data for indices
- `POST /analyze_wedge_pop` — Run wedge pop analysis
- `POST /update_indicators_for_tickers` — Update indicators for a list of tickers
- `POST /run_us_daily_updates`, `/run_hk_daily_updates` — Run the US / Hong Kong daily update pipelines

#### Data Endpoints (`/api/v1/data`)
- `GET /mbs/{market_index}.json` — Market breadth scores
- `GET /market_pe/{index}.json` — Market PE data (supports `spx` and `qqq`, with optional date range)
- `GET /wedge_pop/latest.json` — Wedge pop tickers of today
- `GET /wedge_pop/wedges.json` — Wedge pop tickers since 1 year ago
- `GET /wedge_pop/stats.json`, `/wedge_pop/analysis.json` — Wedge pop statistics and analysis
- `GET /ohlcvw/{ticker}.json` — OHLCV data for a ticker

#### Market Data, Realtime and Diagnostics
- `GET /api/v1/market-data/bars/{symbol}/{interval}` — Bars for a symbol
- `GET /api/v1/market-data/realtime/quote/{symbol}` — Latest realtime quote
- `WS /ws/{client_id}` — Live quote subscriptions; room management under `/api/v1/websocket`
- `/api/v1/diagnostics/*` — Redis subscription and cleanup diagnostics
- `/api/v1/watchlist/*` — Watchlist management

## Vegas Tunnel Signal Emails

When `RUNTIME_ENV=PROD`, MinerService checks the NDX constituents during market hours on the 30m and 65m
intervals. If the latest two bars of a ticker carry a Vegas tunnel or wedge signal, it sends one email:

- **Body**: a plain HTML summary table (ticker, interval, signal, close, EMA12 position against the
  144/169 tunnel, 576/676 trend). Email clients do not run JavaScript, so the body has no chart.
- **Attachment** `vegas-YYYYMMDD-HHMM.html`: a self-contained interactive chart page (open it in a
  browser; works offline). It shows the last 256 bars with volume, EMA 10/12/20/144/169/576/676 and the
  signal markers, follows the system light/dark setting, and adapts to desktop and phone screens.

EMAs are always computed on the full bar history in `DataMiner` (`VegasTunnel`); the chart only slices
the last 256 values and never recomputes them. Charts use the vendored
[TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts) (Apache-2.0), whose
attribution notice and link appear in the page footer. Mail settings come from `MAIL_SENDER`,
`MAIL_SENDER_PWD` and `MAIL_RECEIVERS`.

## Swing Pullback Emails

As a step of the US daily update chain (after the NDX/S&P 500/index daily bars have synced,
not at a fixed time), `swing_pullback_scan_task` looks for
uptrend pullbacks in S&P 500 + Nasdaq-100 members and in ^SPX/^NDX/^RUT:

- **Setup**: close above EMA200 and RSI(2) < 10.
- **Entry**: the next open.
- **Exit**: the first close above EMA5, or after 10 sessions.

The email lists every setup in the top 10% (★★) or top 20% (★) by relative strength,
topped up to 15 with the next strongest, and tracks their open trades (hold or sell). Intraday Vegas emails mark these tickers in a "Swing list" column. The
rules and backtest results are in `docs/plans/2026-12-01-swing-pullback.md`.

The same email has a Kell section. It lists Wedge Pop and EMA Crossback setups, which are
trend-following trades with an intraday stop and an EMA20 trail, and shows which open
trades are due to exit. These two stages beat random entries out of sample, and the other
Kell stages did not. See `docs/plans/2026-12-01-kell-stages.md`.

Backtest the rules on stored daily bars (read-only, uses `MONGO_*`):

```bash
python -m research.swing.backtest                 # S&P 500 + NDX members since 2000
python -m research.swing.backtest --index-series  # ^SPX ^NDX ^RUT, no survivorship bias
python -m research.swing.backtest --stop          # with the 3 ATR stop
python -m research.swing.backtest --kell --indexes iwm  # Kell stages on Russell 2000 names
```

## Market Data MCP Server

`MinerMCP` (container `miner-mcp`) serves the Miner database to MCP clients over Streamable HTTP
(MCP Python SDK `mcp==2.3.0`, protocol 2026-07-28, stateless). It is read-only and never calls
external data providers.

| Tool | What it returns |
|---|---|
| `get_index_constituents` | Tickers of spx / ndx / iwd / iwf / iwm, latest or as of a date (`history_mode=observed_valid_through`) |
| `get_market_data` | OHLCV + `amount_estimate` for one ticker; intervals 5m, 10m, 15m, 30m, 65m, 98m, 130m, 1d, 1w, 1mo; indicators SMA / EMA / MACD / RSI / ATR computed on the full stored history; columnar or object rows; signed cursor paging |
| `get_capabilities` | Supported values, limits, conventions, index coverage (also the resource `market://capabilities`) |

- Endpoints: `http://miner-mcp:8000/mcp` from other containers, `http://127.0.0.1:8765/mcp` from the host.
  Every `/mcp` request needs `Authorization: Bearer $MCP_AUTH_TOKEN`; `/healthz` and `/readyz` are open.
- Only the NYSE regular session is served (timestamps are UTC bar ends; `session_date` is the New York
  trading day). Prices are returned as stored (already adjusted).
- Limits: 2 concurrent computations (a third call gets `resource_busy`), 2000 rows / 50k cells / ~4 MiB
  per page, 120 s per call, per-client and global rate limits. Errors are structured
  (`error.code`, `retryable`, `correlation_id`).

Add it to Claude Code on the host:

```bash
claude mcp add --transport http miner-market-data http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $MCP_AUTH_TOKEN"
```

Domain logic lives in `DataMiner/dataminer/market_data` (no writes, no cache). Design and plan:
`docs/plans/2026-12-01-market-data-mcp-v2.md`.

## Frontend Application (StkGuru)

StkGuru is a React-based frontend application for visualizing financial market data:

### Features
- **Market PE Ratios Chart**: Interactive line chart showing S&P 500 (SPX) and Hang Seng Index (HSI) Price-to-Earnings ratios
- **Market Breadth Chart**: Shows market breadth scores with sector breakdowns
- **OHLCV Candlestick Chart**: Interactive candlestick charts with wedge status indicators
- **Real-time Data**: Fetches data from the Miner backend API
- **Responsive Design**: Works on desktop and mobile devices

### Quick Start for Frontend
```bash
cd StkGuru
npm install
npm run dev
```
Then visit `http://localhost:5173`

## Features

- Automated scraping and updating of financial market data
- Market breadth analytics by sector and index
- Interactive web frontend for data visualization
- Interactive Brokers integration for trading
- Modular, extensible design for easy integration and expansion
- REST API for programmatic access
- Distributed task execution with Celery
- Dockerized for easy deployment and scaling
- Improved deployment speed (using `uv` for Python dependencies)
- Python 3.12 images based on Debian bookworm (`python:3.12-slim-bookworm`)
- Enhanced ticker validation and Russell index ticker handling

## Automation & Background Tasks

- **Background Celery tasks** automatically update end-of-day (EOD) data, ensuring your database is always fresh and up-to-date.
- These tasks include:
  - Market P/E ratio updates
  - Daily data updates for stocks and indices
  - Market breadth calculations
- All background jobs are managed and scheduled via Celery, and can be monitored using the Flower dashboard (`http://localhost:3080/flower`).

## Development & Testing

- Each package has its own tests in `<Package>/test/`, and every `test/run.sh` is the same script.
  It puts the local repo sources ahead of anything installed in site-packages, so tests always run
  against your working copy, from any directory:

```bash
./MinerService/test/run.sh                       # discover all tests of a package
./MinerService/test/run.sh test_vegas_chart      # one module / class / method
PYTHON=/path/to/env/bin/python ./DataMiner/test/run.sh   # pick the interpreter
```

- Some tests need MongoDB, Redis or network access (for example `DataMiner/test/test_vegas_tunnel.py`
  connects to the database); start the compose services first or run individual modules.
- Celery is used for distributed/background tasks
- MongoDB, Redis, and RabbitMQ are orchestrated via Docker Compose

## Dependencies

Python dependencies are managed with [uv](https://docs.astral.sh/uv/) at the repo root (`pyproject.toml`, `uv.lock`). Each package is a workspace member with its own `[project]` metadata. Main dependencies include:
- FastAPI, Uvicorn, fastapi-cors, websockets, redis (MinerService); TradingView Lightweight Charts is vendored for the signal email charts
- Celery, Flower, Gevent (MinerWorkers)
- MongoEngine, Pymongo, jsmin, rich (Detonator, MarketBreadth, DataMiner)
- pandas, yfinance, requests, exchange_calendars, etc. (DataMiner)
- selenium, webdriver_manager (BrowserScraper)
- nautilus_trader, ibapi (MinerTrader)
- React, TypeScript, Highcharts (StkGuru)

**Local development (macOS or Linux):** install [uv](https://docs.astral.sh/uv/getting-started/installation/) on your PATH, then from the repo root run `./i_local.sh`. It runs `uv sync` into an active venv (`$HOME/venv` or conda env `miner` if you use those) or creates a repo-local `.venv` when no virtualenv is active. Commit `uv.lock` after dependency changes so both machines resolve the same versions. **Inside the `minerservice` container,** `./i_local.sh` reinstalls only the six MinerService-stack packages (`uv pip install`, same as before). **Docker builds** install subsets with `uv pip install` during image build. **Deploy**: see [Quick Start](#quick-start).

## TODO

- [ ] **Unify date time handling: format/storage**
- [ ] improve performance of ticker daily info update by tickers grouped by `trade_date` and `yf.Tickers`
- [X] Remove Tushare related docs/codes/comments (no longer used)
- [ ] Add MCP server for stock market data
- [ ] Add SEC EDGAR data
- [ ] Decide how to save tickers with symbol in it, like 'BRK-A' or "BRK.A"
    - [ ] Now we store them as 'BRK.A', maybe 'BRK-A' would be better since it matches SEC and Yahoo data, TBD
- [ ] MongoDB query performance optimization
    - [ ] Replace mongoengine with pymongo
- [X] Improve deployment speed by using uv instead of pip
- [ ] Avoid querying db for trade calendar every time before getting stock data
    - [ ] Add a cache for trade calendar, like 1 day
- [X] Regular Russell index ticker names (class A/class B stock tickers incorrect, like BFA/BFB)
    - Like correcting company ticker based on name and https://www.sec.gov/files/company_tickers.json
- [X] Add Russell index tickers bootstrap, getting history tickers record
- [X] Make MongoDB run in separated container
- [ ] ~~Config proxy from environment variable or command line~~
- [X] 增加日线数据获取失败处理(偶尔,无法从yahoo获取某些股票的日线数据,需要第二天重新获取更新)
- [X] Update Miniconda to Python 3.12
- [X] Update Ubuntu to 24.04
- [X] 优化获取 yahoo 数据时间间隔管理,减少等待时间
- [X] Reduce logs of celery
