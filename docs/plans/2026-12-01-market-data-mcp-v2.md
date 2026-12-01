# Market Data MCP v2 — 需求分析、方案与落地计划

- 日期：2026-12-01
- 分支 / worktree：`plan/market-data-mcp-v2` @ `.worktrees/market-data-mcp-v2`（基于 `main` 8dc0084）
- 状态：**已批准**（2026-12-01，决策见第 7 节）
- 前作：`feature/market-data-mcp`（`.worktrees/market-data-mcp`），设计文档 `docs/superpowers/specs/2026-08-08-market-data-mcp-server-design.md`
- 相关：`docs/plans/2026-12-01-us-23x5-trading.md`（美股 23/5 交易适配）

---

## 1. 背景与复盘

v1 计划 24 个任务，做了 10 个半（约 15.7k 行，全部在 DataMiner 数据层），MCP 协议层一行未写，从 2026-08-13 起停滞。根因：

| 问题 | 表现 |
| --- | --- |
| 自加的强一致性需求 | "指标持久化缓存 + 源数据变动立即失效 + 分页不能混版本" 推出了修订号 CAS 协议、租约、fencing、series inception 等 5k+ 行并发控制代码 |
| 收益与成本不匹配 | 单只股票日线全历史 ≈ 16k 行、5m ≈ 2 万行，pandas 全量计算 EMA/RSI/ATR 为毫秒级，持久缓存没有性能必要性 |
| 评审循环不收敛 | 几乎每个任务 1–3 轮修复，每轮修复引入新竞态；单任务估时 2–3h，实际数天 |
| 交付顺序 | 先做最难最底层，没有可调用的端到端切片，无法尽早验证价值 |

v2 原则：**先交付可用的端到端切片，再按实测需要加复杂度**；能从 v1 复用的纯函数模块直接移植。

## 2. 需求分析

### 2.1 用户与场景

| 调用方 | 场景 | 访问路径 |
| --- | --- | --- |
| 内网 AI agent / 策略服务（未来 MinerTrader、Vegas 等） | 拉某只股票某周期 K 线 + 指标、拿指数成分股做全市场扫描 | Compose 内网 `http://miner-mcp:8000/mcp` |
| 开发者本机的 Claude Code / Claude Desktop | 研究、问答（"NDX 里今天哪些股票 EMA144/169 金叉"） | **待决策 D1**：是否开放 host 回环端口 |

### 2.2 功能需求（保留 v1 的业务语义）

**F1 `get_index_constituents(index, as_of_date?)`**
- index ∈ {spx, ndx, iwd, iwf, iwm}。
- 无日期：返回最新列表。有日期：返回 `as_of_date ≥ 请求日期` 的最早存档；早于最早存档 → `coverage_unavailable`；晚于最新存档 → 返回最新并 `stale=true`。
- 输出明示局限：`history_mode = observed_valid_through`（现有数据只记录"截至某天有效"，不是严格生效日历史）。
- ticker 顺序稳定、规范化、去重。空存储 → `data_not_found`。

**F2 `get_market_data(ticker, start, end, interval, indicators?, include_partial?, output_format?, page_size?, cursor?)`**
- 周期：原生 5m、1d；派生 10m/15m/30m/65m/98m/130m（自 5m）、1w/1mo（自 1d）。
- 时段：**仅 NYSE 常规时段**（09:30–16:00 ET，按交易所日历处理夏令时、半日市）；派生日内 K 线从 09:30 ET 对齐、不跨交易日、收盘截断。
- 每行：`timestamp`（K 线结束时刻，UTC RFC 3339）、`session_date`（交易日，ET）、OHLCV、`amount_estimate = (H+L+C)/3 × volume`。
- 指标：SMA / EMA / MACD / RSI(Wilder) / ATR(Wilder)，周期 2–2000，最多 50 组配置；在目标周期上计算；EMA 与 `ewm(span, adjust=False)` 一致且**从全历史起算**（与 Vegas 邮件同一口径）。列名 `ema:20`、`macd:12/26/9.line` 等。
- 价格原样返回（库内已复权，不二次复权），元数据声明 `price_adjustment=stored_adjusted`。
- 不补缺失 K 线、不前向填充。未收盘周期默认不返回，`include_partial=true` 时返回并标记。
- 分页：按时间升序；HMAC 签名游标，1 小时过期；底层数据变化 → `cursor_stale`，不混数据。
- 输出：`columnar`（默认）或 `objects`。

**F3 能力发现**
- 资源 `market://capabilities` + **同内容工具 `get_capabilities`**（很多 MCP host 不把资源暴露给模型，v1 只做资源是个坑）。
- 内容：支持的指数/周期/指标及参数范围、分页上限、时间约定、时段说明、算法版本、成分股可解析日期范围。

### 2.3 非功能需求

| 类别 | 要求 |
| --- | --- |
| 协议 | MCP Streamable HTTP，无状态 + JSON 响应（2026-07-28 规范为无会话模式，SDK v2 同时兼容旧版本） |
| 只读 | 不提供写接口、不允许任意查询、不在请求路径上访问外网（不调 SEC/yfinance） |
| 安全 | 输入 schema 封闭（拒绝未知字段）；校验 Host/Origin（防 DNS rebinding）；按客户端 + 全局限流；不打印密钥；日志不记录行数据 |
| 资源 | 单请求超时 120 s；单页 ≤ 2000 行、≤ 50k 单元格、≤ 4 MiB；容器 1.5 GB / 2 核；同时最多 2 个重计算，超出返回 `resource_busy` |
| 性能 | 单页（日线全历史 + 50 组指标）p95 ≤ 2 s；冷启动首个请求 ≤ 5 s |
| 错误 | 固定错误码：`invalid_argument` `coverage_unavailable` `data_not_found` `cursor_invalid` `cursor_stale` `resource_busy` `rate_limited` `dependency_unavailable`；带 `correlation_id`，不暴露内部异常 |
| 部署 | Compose 默认服务、无 host 端口（除非 D1 选开放）、`/healthz` `/readyz`；`deploy.sh` 等健康后才算成功；不连带启动 trading profile |
| 可观测 | 结构化日志：correlation id、工具名、ticker、interval、行数、耗时、错误码 |

### 2.4 明确不做（v2 首版）

- 持久化指标缓存、修订号/CAS 协议、租约、series inception（v1 Task 7–11 全部不移植）。
- 盘前盘后、夜盘数据（见 23/5 文档；接口预留 `session` 参数位，首版只接受 `regular`）。
- 严格历史成分股（v1 的 Phase 2）。
- OAuth（仅内网；若 D1 开放 host 端口则加 bearer token，见下）。

### 2.5 关键约束与已发现问题

1. **现有 65m 重采样在冬令时错位**（已用代码实测确认）：`Detonator/detonator/_data_converter.py::_resample_ohlcv_session` 把锚点写死为 13:30 UTC，冬令时开盘是 14:30 UTC，导致第一根 65m K 线只含 1 根 5m 数据、后续全部错位。影响当前 Vegas 65m 信号（11 月–3 月）。MCP 必须使用交易所日历对齐，此 bug 在 23/5 文档 P0 中单独修。
2. 现有 `IndexTickers` 查询语义、`TickerDailyInfo` 无复权来源字段 —— 沿用 v1 的"声明式"处理。
3. Detonator `make_db_connection` 按 RUNTIME_ENV 硬编码库名 —— 复用 v1 Task 1（支持显式 `MONGO_HOST/PORT/DB`）。
4. MCP SDK：v1 钉的是 `mcp==2.0.0`，现最新 2.3.x（2026-10）。开工第一步复核版本与 API（见 T0）。

## 3. 方案

### 3.1 架构

```
┌──────────── Compose 内网 ────────────┐
│  client ──HTTP──► miner-mcp:8000/mcp │
│                   │  MinerMCP (协议层) │
│                   │   - 工具注册/schema  │
│                   │   - 校验/默认值      │
│                   │   - 游标签名/限流    │
│                   │   - 错误映射         │
│                   ▼                     │
│              DataMiner.market_data      │
│               (领域层，纯函数为主)        │
│   symbols / membership / bars(session)  │
│   resample / indicators(ta-v1) / query  │
│                   │                     │
│                   ▼                     │
│               MongoDB (只读)             │
└────────────────────────────────────────┘
```

- **MinerMCP**：新的工作区包，只做协议；用 SDK 高层 API（FastMCP / v2 对应的 `MCPServer`）+ pydantic 模型生成 input/output schema，比 v1 的低层 API 少大量样板代码（v1 选低层是为了精确控制 schema，高层 + pydantic `extra='forbid'` 已能满足）。
- **DataMiner.market_data**：领域层，MCP 和现有服务（Vegas、Maintainer）将来都可复用；只读。

### 3.2 读路径（无持久缓存）

```
请求 → 校验+默认值 → 限流 → 重计算闸门(2 槽,非阻塞)
  → 读原生 K 线（5m 或 1d，该 ticker 全历史，按需截至 end）
  → 规范化时间（period-end UTC、session_date ET、只保留常规时段）
  → 派生周期聚合（交易所日历对齐、整桶物化后再按 start/end 过滤）
  → 指标在目标周期全序列上计算
  → 计算 source_digest（见 3.3）
  → 过滤 start/end、cursor 之后的行 → 按行/单元格/字节上限切页
  → 签发下一页游标
```

- 全历史读取：日线 ≤ 16k 行，5m ≤ 2 万行（108 只 ticker），单次读取 + 计算预计 < 300 ms，在 1.5 GB 内存内充裕。
- 进程内 LRU（可选、T9 做，按实测）：key = (ticker, native interval, source_digest)，缓存规范化后的原生 K 线 DataFrame，上限 256 MB。数据一变 digest 就变，天然失效，不需要任何协议。
- 计算在线程池（2 线程）中执行，不阻塞事件循环；第三个并发重计算直接 `resource_busy`。

### 3.3 分页一致性：用 digest 取代修订号协议

- 首页时计算 `source_digest = sha256(截至首页水位线 watermark 的原生 K 线行内容)`，与 `watermark`（首页时最新原生 K 线时间）一并写入游标。
- 翻页时重算截至同一 watermark 的 digest：
  - 相等 → 继续（新追加的 K 线在 watermark 之后，不影响已发出的页；EMA 只依赖过去，值不变）。
  - 不等（例如拆股后 yfinance 重新复权、历史修正、删除）→ `cursor_stale`。
- 代价：每页重读 + 哈希一次全序列（毫秒级）。好处：**零写入、零并发协议、零迁移**，且对拆股复权这一最常见的"历史变动"正确。
- 游标内容：`{v, fingerprint(规范化查询的 RFC 8785 JSON 的 sha256), last_ts, watermark, source_digest, algo_version, bars_version, iat, exp}`，base64url + HMAC-SHA256，密钥 `MCP_CURSOR_HMAC_SECRET`（32 字节，部署时生成一次、存 `Deploy/.env`）。

### 3.4 从 v1 分支移植（cherry-pick + 复审 + 去掉缓存/修订依赖）

| v1 提交/模块 | 内容 | 处理 |
| --- | --- | --- |
| `60aa467` Detonator `_db.py` | 显式 `MONGO_HOST/PORT/DB`，TEST/DEV 不能连 PROD 库 | 直接移植 |
| `2653b86..483c6ce` `_contracts.py` `_errors.py` `_symbols.py` | 领域契约、错误、ticker 规范化 | 移植，删修订/缓存相关字段 |
| `3bf53db..5cdab99` `_membership.py` | 成分股存档边界解析 | 直接移植 |
| `711efcd..efa0d3e` `_source.py` 读部分 | 规范化原生 K 线读取 | 只取读路径，删 writer/revision |
| `212521a..fe37154` `_resample.py` `_calendar.py` | 交易所时段聚合 | 直接移植（已处理夏令时、半日市） |
| `d3e486c..6a28998` `_indicators.py` | ta-v1 指标 | 移植，去掉 checkpoint 状态（全量计算不需要） |
| Task 7–11（revision/cache/operations） | — | **不移植**，保留在旧分支备查 |

### 3.5 与 23/5 交易的衔接

- 领域层引入 `MarketSession`（overnight / pre / regular / post）与 `trade_date_of(ts)`（21:00 ET 换日）概念，由 23/5 文档的 P1 提供；MCP 首版只开放 `regular`。
- 日线 `volume` 在 2026-12-06 后可能包含夜盘成交（OHLC 不含，见 23/5 文档），capabilities 中声明 `daily_volume_scope`。

## 4. 任务分解与计划

估时为纯开发时间（含测试），按 TDD；每个任务一个提交。

### 阶段 0：准备（0.5 天）

| # | 任务 | 产出 / 验收 |
| --- | --- | --- |
| T0 | 复核 MCP Python SDK 最新稳定版、高层 API 名称、stateless/json_response、DNS rebinding 配置；写 20 行 spike 服务器用官方客户端连通 | spike 跑通；在本文件"决策记录"写下钉的版本 |
| T1 | 起一个**隔离的**测试 MongoDB（独立端口、独立容器名，禁止连 27017 生产库），写 `DataMiner/test/market_data/_mongo.py` fixture 与种子数据脚本 | `./run.sh` 可在无生产库情况下跑集成测试 |

### 阶段 A：领域层（2–2.5 天）

| # | 任务 | 验收 |
| --- | --- | --- |
| T2 | 移植 Detonator 显式 Mongo 设置（v1 `60aa467`） | `Detonator/test/test_db.py` 通过；旧调用方行为不变 |
| T3 | 移植契约 / 错误 / ticker 规范化，删修订缓存字段 | 单测通过 |
| T4 | 移植成分股解析，实现 `get_index_constituents` 领域函数 | 单测 + 集成测试（覆盖早于/区间内/晚于/无日期/空存储） |
| T5 | 原生 K 线只读查询 + 时间规范化（period-end、session_date、常规时段过滤） | 夏令时/冬令时/半日市样例通过 |
| T6 | 移植交易所时段重采样（10m–130m、1w、1mo） | 冬令时 65m 对齐正确的回归测试；98m 尾桶截断 |
| T7 | 移植 ta-v1 指标（全量计算版），对照 pandas golden 值 | EMA 与 `ewm(adjust=False)` 误差 < 1e-9；RSI/ATR 与参考实现一致 |
| T8 | `MarketDataService`：组装读路径、source_digest、行/单元格/字节切页、2 槽闸门、超时 | 集成测试：分页拼接 = 一次性结果；拆股模拟 → stale；第三个并发 → busy |

### 阶段 B：MinerMCP 协议层（2–2.5 天）

| # | 任务 | 验收 |
| --- | --- | --- |
| T9 | 新建 `MinerMCP` 包、加入 uv workspace、`run.sh`、设置加载（pydantic-settings，密钥校验） | `uv lock` 通过；`./run.sh` 空测试通过 |
| T10 | pydantic 请求/响应模型（`extra='forbid'`）、默认值、语义校验、规范化查询 fingerprint | schema 快照测试；非法输入均返回 `invalid_argument` + field 路径 |
| T11 | 游标签名/校验/过期 | 篡改、过期、换参数 → `cursor_invalid`；digest 变 → `cursor_stale` |
| T12 | 限流（令牌桶，按客户端 IP + 工具 + 全局）与错误信封 | 超限 → `rate_limited` + `retry_after_ms`；未知异常 → JSON-RPC -32603 只含 correlation_id |
| T13 | 注册 3 个工具 + 1 个资源，Streamable HTTP（stateless + JSON），Host/Origin 校验，`/healthz` `/readyz` | 用官方 MCP 客户端做端到端契约测试（tools/list、tools/call、resources/read） |
| T14 | （可选，按实测）进程内 LRU 缓存原生 K 线 | 命中率与延迟对比数据 |

### 阶段 C：部署与验收（1–1.5 天）

| # | 任务 | 验收 |
| --- | --- | --- |
| T15 | `Deploy/mcp/Dockerfile` + release staging（沿用 miner/maintainer 模式）、`deploy.sh` 拷贝 MinerMCP、校验 `MCP_CURSOR_HMAC_SECRET`（只打印 SET/<unset>） | 本地构建成功 |
| T16 | `compose.yaml` 增加 `miner-mcp`（无 ports、healthcheck、内存/CPU 上限）、mongodb healthcheck、`up --wait` | 部署后 `miner-mcp` healthy；trading profile 未被启动 |
| T17 | 冒烟测试（从同网容器调用三个工具）+ 性能测试（日线全历史 50 组指标 p95）+ README / 运行手册 | 记录性能数据；README 新增 MinerMCP 章节 |
| T18 | （若 D1 选开放）host 回环端口 + bearer token + Claude Code 配置示例 | 本机 `claude mcp add` 可连通 |

**总计约 6–7 个工作日**（v1 剩余 13 个任务按原节奏远超此数）。

### 里程碑

1. M1（阶段 A 完成）：Python 里可直接调用领域函数拿到正确数据。
2. M2（T13 完成）：本机起服务，MCP 客户端可调用全部工具。
3. M3（T17 完成）：部署到生产 Compose，冒烟与性能通过。

## 5. 风险

| 风险 | 缓解 |
| --- | --- |
| 移植模块依赖 revision/cache 类型，剥离成本超预期 | T3/T6/T7 允许"参考重写"，以 v1 测试用例为 golden |
| SDK v2 API 与预期不符 | T0 spike 先验证，再定 T13 方案 |
| 单进程全量计算在 50 组 MACD × 5m 全历史下超时 | T8 加性能基线；不达标再做 T14 缓存或限制 5m 回看窗口（需重新约定 EMA 口径） |
| 拆股后历史复权导致频繁 `cursor_stale` | 预期行为，客户端从首页重来；在错误信息中说明 |
| 测试误连生产库 | T1 fixture 强制拒绝 27017 / 生产库名 |

## 6. 待决策（批准时请一并回复）

| # | 问题 | 选项（**推荐**） |
| --- | --- | --- |
| D1 | 是否让本机 Claude Code / Desktop 直接连 | A 仅内网（与 v1 一致）；**B 额外开放 `127.0.0.1` 回环端口 + bearer token** |
| D2 | v1 分支如何处置 | **A 保留分支不合并，移植后归档**；B 删除 |
| D3 | 是否把"冬令时 65m 错位"修复先于 MCP 单独上线 | **A 先单独修**（影响当前 Vegas 信号）；B 随 MCP 一起 |
| D4 | 首版是否加入 `search_tickers`（按名称/前缀找 ticker） | **A 不加，首版保持 3 个工具**；B 加 |

## 7. 决策记录

| # | 结论 |
| --- | --- |
| D1 | **B**：额外开放 `127.0.0.1` 回环端口 + bearer token（T18 纳入必做） |
| D2 | **删除** v1 分支。已于 2026-12-01 删除 `feature/market-data-mcp` 及其 worktree；移植来源存档在 `.worktrees/archive/`（git 忽略）：`feature-market-data-mcp.bundle`（33 个提交，`git fetch <bundle> feature/market-data-mcp` 可恢复）、Task 11 未提交改动 patch/tgz、SDD 笔记 |
| D3 | **A**：65m 冬令时错位单独先修（见 23/5 文档 P0） |
| D4 | **A**：首版不加 `search_tickers` |
| SDK | `mcp==2.3.0`（PyPI 最新稳定版，2026-10-02），uv 锁定 |

### T0 spike 结论（2026-12-01，`mcp==2.3.0`）

- 高层 API 是 `mcp.server.MCPServer`（v1 的 FastMCP 在 v2 改名）。`@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True), structured_output=True)` 由函数签名生成 inputSchema、由返回的 pydantic 模型生成 outputSchema。
- `mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(...))` 返回 Starlette 应用；官方客户端协商到 **2026-07-28** 协议。
- Host 不在白名单 → **421**；Starlette 中间件做 bearer token → 无 token **401**（D1 的 token 认证用此方案，比 SDK 的 OAuth `token_verifier` 简单）。
- 工具函数可直接返回 `CallToolResult(is_error=True, structured_content={...})`，结构化错误信封可行。
- 未捕获异常 → 客户端只看到 `Error executing tool <name>`，内部细节不泄漏（满足错误需求）。
- **注意 1**：未知参数被静默忽略（inputSchema 没有 `additionalProperties: false`）→ T10 需自行拒绝未知字段，并在 schema 中补 `additionalProperties: false`。
- **注意 2**：SDK 自带的参数校验失败返回纯文本 pydantic 报错 → 工具签名用宽松类型，由我们的请求模型校验并返回 `invalid_argument` 结构化错误。
- 请求体上限 4 MiB 为 SDK 默认（超出 413）。

## 8. 实施记录（2026-12-01）

| 任务 | 状态 | 提交 / 说明 |
| --- | --- | --- |
| T0 SDK spike | ✅ | `94d9997`，`mcp==2.3.0` |
| T1 隔离测试库 | ✅ | 容器 `miner-mcp-test-mongo` @ `127.0.0.1:27028`；fixture 拒绝 27017、每个测试独立库并在结束时删除 |
| T2 显式 Mongo 设置 | ✅ | `d535abd`（自 v1 `60aa467` 移植） |
| T3–T8 领域层 | ✅ | `c30cd72` `DataMiner/dataminer/market_data`：契约 / 时段 / K 线合成 / 指标 / 服务；纯函数测试 15 个 + 集成测试 9 个 |
| — 依赖声明 | ✅ | `4ee1c37` Detonator、DataMiner 补齐实际 import 的依赖 |
| T9–T13 MinerMCP | ✅ | `b19b5c0`；端到端测试 8 个（真实 HTTP + 官方客户端） |
| T14 进程内缓存 | ⏸ | 按计划视实测决定；当前不做 |
| T15–T16 部署 | ✅ | `Deploy/mcp`、compose 服务 `mcp`、deploy.sh 密钥校验 |
| T17 冒烟 / 性能 / README | ✅ | 生产冒烟通过（宿主机端口 + 容器内网）；服务端日线全历史 89 列 561 行约 0.11–0.14 s，客户端往返 p50 0.67 s；65m 首次调用 2.0 s（含交易日历构建）；常驻内存约 270 MiB |
| T18 本机访问 | ✅ | `127.0.0.1:8765` + bearer token |

与原计划的差异：

- 领域层以 pandas 向量化重写（v1 的逐 bar dataclass 不适合全量计算），v1 只直接移植了 `_errors`、`_symbols`、`_membership` 与测试用例思路。
- 开放周期（未收盘）的 `timestamp` 取该周期的计划结束时间（v1 为最后一根源 K 线结束时间），保证翻页排序稳定。
- 额外错误码 `deadline_exceeded`。
- MongoDB 未加 healthcheck（加了会重建生产 mongodb 容器），`miner-mcp` 依赖 `service_started`，自身 readiness 检查 ping 数据库。
