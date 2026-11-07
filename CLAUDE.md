# PersonalQuantPlatform — 架构规范（CLAUDE.md）

本文件是本仓库的最高开发规范。任何代码变更都必须遵守；与本文件冲突的需求须先提出、确认后修改本文件，再改代码。

## 0. 项目定位与阶段

个人量化平台。**最终产品形态是云端 Web 应用**：后台服务在云服务器上持续运行，用户通过手机或桌面 Chrome 经 HTTPS 登录使用（见第 10 节目标架构）。本地 MacBook 只是开发环境，不是运行环境。

按阶段推进，**每个阶段只做该阶段范围内的事**：

| 阶段 | 内容 | 状态 |
|---|---|---|
| Phase 2 | Market Data Engine（数据接入层） | 进行中：Step 0 ✅ Step 1 ✅（PostgreSQL / 迁移 / Exchange Calendar）Step 2B 待验收（统一数据模型 / Instrument Registry / 24 标的） |
| 后续 | Factor Engine / Risk Engine / Backtesting Engine / Portfolio Optimization / Market Regime Detection | 未开始，**禁止提前开发** |
| 后续 | Web 平台：FastAPI 后端 + React/TypeScript 响应式前端 + WebSocket + 认证 | 未开始，**禁止提前开发** |
| 后续 | 云端部署（容器化、HTTPS、生产配置） | 未开始，**禁止提前开发部署代码** |
| 后续 | 实盘交易 | 未开始；须满足 10.5 的独立授权与风险确认 |

当前阶段内的步骤（Step 0 ~ 9）每完成一步必须：运行测试 → 全部通过 → 汇报 → 等待确认后再进入下一步。

## 1. 硬性规则（不可违反）

1. **绝不伪造行情/财务数据。** API Key、权限、网络缺失时，明确报告"缺少什么、如何配置"，不得用模拟数据冒充真实数据。单元测试中人工构造的输入只能存在于 `tests/`，必须标注为测试数据，**永不写入生产数据表**。
2. **不假设 API 有权限。** 每个数据源必须实现 `verify()` 实际调用验证，结果记录到 `provider_status`。
3. **不得硬编码监控列表、标的代码映射、数据源优先级。** 这些都是数据库中的可配置数据；YAML 种子文件仅用于初始导入。
4. **业务模块不得直接 import 某个数据供应商的 SDK 或 Provider 实现。** 只能依赖 `pqp.core` 中的统一模型和 `pqp.market_data.providers.base` 中的抽象接口。
5. **所有时间一律 timezone-aware UTC 存储**（PostgreSQL `timestamptz`）。交易所本地时间只在展示层和日历计算中转换。禁止 naive datetime。
6. **秘钥只从环境变量 / `.env` 读取**，`.env` 不入库；日志、异常、`repr` 中不得输出秘钥（统一用 `pydantic.SecretStr`）。
7. 每个模块完成后先跑 `uv run pytest`，通过后再继续。
8. **代码必须能在无界面的 Linux 云服务器上运行**：不得依赖 macOS 专有路径/工具、本机 GUI、浏览器保持打开或交互式输入；路径、主机名、端口全部来自配置（见 10.3）。
9. **任何下单/改单/撤单等实盘交易操作，必须经过独立授权与风险确认**（见 10.5），不得与行情、分析功能共用权限，不得由自动流程绕过。

## 2. 技术栈

- Python **3.11**，依赖与虚拟环境由 **uv** 管理（`uv sync`、`uv run ...`）
- pandas、SQLAlchemy 2.x（ORM + Core）、Alembic（迁移）、psycopg 3
- PostgreSQL（主存储）；Redis 后续需要时再接入（实时行情 pub/sub、WebSocket 扇出、缓存）
- 目标架构（后续阶段）：FastAPI（后端 API + WebSocket）、React + TypeScript（前端）
- pydantic v2 / pydantic-settings（模型与配置）
- pandas_market_calendars（交易日历，底层基于 exchange_calendars）
- typer + rich（CLI）、httpx + tenacity（HTTP 与重试）
- pytest、ruff、mypy

## 3. 代码组织

```
src/pqp/
├── core/            # 与供应商无关的统一领域模型、枚举、配置、日志、异常
├── calendar/        # Exchange Calendar：交易时段、盘前盘后、夏令时、节假日、提前收盘
├── instruments/     # Instrument Registry：标的主数据、交易所、供应商代码映射、监控列表
├── market_data/
│   ├── providers/   # base.py 抽象接口 + 每个数据源一个独立模块（可独立替换）
│   ├── realtime/    # 实时订阅管理、心跳看门狗、断线重连
│   ├── history/     # 历史 K 线获取、分页、限流
│   ├── quality/     # 数据质量检测与评分
│   └── priority/    # 数据源优先级、交叉验证、选优（consolidation）
├── storage/         # SQLAlchemy 模型、仓储（repository）、raw 数据落地
└── cli/             # 命令行入口（开发/运维工具，不是最终用户界面）
tests/unit/          # 纯逻辑测试，无网络、无数据库
tests/integration/   # 真实 API / 真实数据库；缺凭证时 skip 并说明缺什么
```

依赖方向（只允许自上而下）：

```
cli → market_data.{realtime,history,quality,priority} → providers.base / instruments / calendar / storage → core
providers.<vendor> → providers.base → core
```

`core` 不依赖任何其它 `pqp` 子包。各 `providers.<vendor>` 之间互不依赖。

后续阶段新增（**现在不创建**），位置预留如下：

```
src/pqp/services/    # 常驻后台进程入口：行情采集 worker、调度器（无 UI，可独立部署）
src/pqp/api/         # FastAPI：REST + WebSocket，只依赖业务服务层，不直接调用 Provider
src/pqp/auth/        # 用户、会话/Token、权限
web/                 # React + TypeScript 前端（独立构建）
deploy/              # 容器与部署配置
```

`cli`、`services`、`api` 都是"入口层"，彼此平级，只调用下层业务模块，**业务逻辑不得写在入口层**，确保同一逻辑可被 CLI、后台 worker、Web API 共用。

## 4. 架构要求

### 4.1 模块化与可替换数据源
- 每个数据源是 `providers/<vendor>.py` 中的一个类，实现一个或多个能力接口：`QuoteStreamProvider`、`HistoryProvider`、`FundamentalsProvider`、`MacroProvider`、`FilingsProvider`。
- Provider 通过注册表（registry）按名称发现与实例化，业务代码按"能力"请求 Provider，而不是按供应商名。
- Provider 只负责：取数 → 保存原始响应 → 转换为统一模型。不做选优、不做跨源逻辑。
- 数据源必需的第三方 SDK 作为 optional extras 安装，缺失时该 Provider 报告"不可用"，不影响其它模块。

### 4.2 Instrument Registry（`pqp.instruments`，迁移 0003）
- **身份**：`instrument_id` 是唯一身份，永不复用、永不修改；所有业务表只通过它关联标的，**不使用任何 symbol 作为外键**。
- **不凭 symbol 判断同一资产**：规范代码只是标签，唯一性仅限"同市场 + 同资产类型 + 未退市"（`uq_instruments_live_symbol`）；同名的股票/ETF/指数可以并存，退市后代码可被新标的复用（新 `instrument_id`）。导入/合并时属性不一致一律报冲突，不自动合并。
- **资产类型**：`STOCK` / `ETF` / `INDEX`；`OPTION` / `FUTURE` 已预留（枚举、`ref.derivative_contracts`、`UNDERLYING` 关系），暂无数据源支持。
- **规范代码 vs 供应商代码**：规范代码（如 `BRK.B`、`SPX`、`COMP`）存 `ref.instruments`；供应商代码只存 `ref.symbol_mappings`（如 yfinance `BRK-B`、`^GSPC`）。
- **供应商映射**：每个数据源独立一行，带 `valid_from/valid_to`（半开区间）、`verification_status`（VERIFIED / UNVERIFIED / UNKNOWN / FAILED）、`verified_at`、`attributes`（如 IBKR `sec_type`）。数据库排他约束保证任一日期：每个 (标的, 数据源) 只有一个映射、每个 (数据源, 供应商代码) 只指向一个标的。改代码 = 关闭旧行 + 新增一行（`remap`），不改写历史。**只有真实 API 验证过的映射才能标 VERIFIED。**
- **标识符**：`ref.instrument_identifiers`（ISIN / FIGI / CUSIP / CIK / LEI…，带有效期）。CIK、LEI 为发行人级，允许多个份额类别共享。
- **生命周期**：`rename`（改代码，保留 `instrument_id`，写 `ref.symbol_history`）、`delist`（关闭映射、移出监控列表、保留全部历史）、`relist`（同一标的重新上市，新增 `ref.listing_periods` 记录）。退市标的永不删除；`delete` 只允许删除无任何引用的误建标的。
- **关系**：`ref.instrument_relations`（带有效期），如 ETF `TRACKS` 指数（SPY→SPX、QQQ→NDX、DIA→DJI、IWM→RUT），类型规则在 `RELATION_RULES` 中校验。
- **监控列表**：`ref.watchlist_members` 保留完整加入/移除历史（`removed_at`、`removal_reason`），支持任意时点查询。
- **审计**：所有注册表变更写入 append-only 的 `ref.registry_events`（actor、before/after、reason）。
- 初始清单：`config/watchlist.seed.yaml`（文档 `docs/watchlist.md`），用 `mdata seed` 幂等导入；导入后以数据库为准。

### 4.2.1 资产类型差异（`pqp.core.asset_profiles`）
- 每种资产类型有 `AssetProfile`：是否可交易、数值单位（`PRICE` / `INDEX_POINTS`）、是否有公司财务报表、是否有公司行动、是否应有成交量/买卖盘/逐笔/盘口、是否有盘前盘后、是否有到期日。
- **指数**：不可交易、单位为指数点、无财务报表（无 PE/EPS）、无成交量/买卖盘。**ETF**：可交易、有分红拆股，但无经营公司财务报表。
- 估值、基本面、数据质量、交易执行等模块**必须读取 profile / 标的字段**（`is_tradable`、`value_unit`、`has_financial_statements`），不得假设所有标的都像普通股票。
- 新增股票/ETF/指数只是数据操作（注册 + 映射 + 关系），不需要改代码或表结构。

### 4.2.2 统一行情数据模型（`pqp.core.models`）
- `Quote`、`Trade`、`Bar`、`OrderBook`(+`BookLevel`)、`CorporateAction`、`TradingSession`：pydantic 不可变模型，与数据库/供应商无关（`pqp.core` 禁止 import SQLAlchemy、YAML、供应商 SDK，有测试校验）。
- 时间戳必须带时区，统一转为 UTC；供应商缺失的字段一律可为空；只校验结构，不因数值异常（负价、交叉盘口）拒绝数据。
- 字段名与 normalized 层表列一一对应（有测试校验）：`md.quotes`、`md.trades`、`md.bars`、`md.order_book_snapshots`、`ref.corporate_actions`。
- 分层边界：raw（`raw.payloads`，原样）→ normalized（上述模型，每源一行，`raw_ref_id` 回指）→ curated（跨源选优，仅由 priority 模块写入）。

### 4.3 Exchange Calendar
- 统一封装在 `pqp.calendar`，其它模块不得直接调用 pandas_market_calendars。
- 必须正确处理：常规交易时段、盘前（04:00–09:30 ET）/ 盘后（16:00–20:00 ET）、夏令时切换、节假日、提前收盘（如感恩节次日 13:00 收盘）。
- 对外接口返回 UTC 时间；提供 `session_of(ts) → PRE / REGULAR / POST / CLOSED`、`is_trading_day`、`expected_bar_starts(interval, start, end, extended)`（供缺失检测使用）、`next_open` / `previous_close`、`period_bar_start`。
- **K 线时间戳约定（所有 Provider 必须遵守）**：
  - 分钟/小时线以**起始时间**标记；含盘前盘后时，每个时段（PRE/REGULAR/POST）各自从时段起点对齐，常规时段的 K 线总是对齐 09:30 ET（如 1h：09:30、10:30…15:30），时段最后一根可能不足一个周期。
  - 日线 `bar_start_ts` = 该交易日常规开盘时间（UTC）；周线/月线 = 该 ISO 周/自然月首个交易日的常规开盘时间。
  - 供应商自身的时间标签原样保存在 `source_ts`，转换后的标准时间写入 `bar_start_ts`。

### 4.4 原始数据与标准化数据分离（分层）
数据库按 schema 分层：

| schema | 用途 | 写入规则 |
|---|---|---|
| `ref` | 主数据：instruments、exchanges、data_sources、symbol_mappings、watchlists、source_priority | 可更新，保留有效期/历史 |
| `raw` | 原始响应（JSONB / 原始文本 + 元数据），按数据源、接口、请求参数存档 | **只追加（append-only），不修改、不删除** |
| `md` | 标准化行情：quotes、bars，**每个数据源独立一行** | 按唯一键幂等 upsert，修订保留版本 |
| `fund` | 标准化基本面/财务/监管申报 | 同上，point-in-time |
| `macro` | 标准化宏观指标（含发布版本 vintage） | 同上，point-in-time |
| `dq` | 数据质量事件、质量评分、交叉验证结果、provider_status | 只追加 |
| `curated` | 按优先级与质量选优后的"最佳值"视图/表，供下游引擎使用 | 可重算，记录选自哪个源 |

标准化记录通过 `raw_ref_id` 指回其原始记录，保证可以从 raw 重新生成 md/fund/macro。

数据库层强制（触发器，迁移 0001）：
- `raw.payloads`、`md.bar_revisions`、`dq.*`：UPDATE / DELETE / TRUNCATE 一律报错（append-only）。
- `md.bars` 的价格/成交量/`is_final` 变化时，旧值自动归档到 `md.bar_revisions`，`revision` +1。
- 所有含 `updated_at` 的表由触发器维护 `updated_at`；新增此类表时必须加入迁移中的触发器列表（有单元测试校验）。
- 数据库**不拒绝异常价格**（负价、bid > ask 等照常入库），由 `quality` 模块标记，避免静默丢数据。
- 枚举以 `VARCHAR + CHECK` 存储（扩展只需新迁移改 CHECK），Python 侧定义在 `pqp.core.enums`，**已有枚举值禁止改名**。
- `md.bars` 主键：`(instrument_id, source, interval, adjustment, bar_start_ts)`；`adjustment = NONE` 为原始未复权价格。

### 4.5 数据可追溯性
所有行情与财务记录必须包含：

| 字段 | 含义 |
|---|---|
| `source` | 数据源（引用 `ref.data_sources`） |
| `source_ts` | 数据源给出的原始时间戳（事件/成交/K线起始时间），UTC |
| `received_at` | 本系统收到数据的时间，UTC |
| `ingested_at` | 写入数据库时间 |
| `updated_at` | 最近一次修改时间 |
| `quality_status` | `UNCHECKED` / `VALID` / `SUSPECT` / `INVALID` |
| `raw_ref_id` | 指向 raw 层原始记录 |

延迟 `latency = received_at - source_ts` 必须可计算并记录。

### 4.6 数据源优先级、质量评分、交叉验证
- 不同数据源的同一数据**各自独立存储，绝不互相覆盖**。
- `ref.source_priority`：按 (数据类别, 资产类型/标的, 区间) 配置数据源优先级，可在数据库中调整。
- 每条记录/每个批次有质量评分（0–100），由 `quality` 模块计算，依据：完整性、及时性（延迟）、异常检测结果、与其它源的一致性。
- 交叉验证：同一标的同一时间点多源比较，偏差超过阈值记录到 `dq` 并降低相关记录质量评分。
- `curated` 层选优规则：在 `quality_status != INVALID` 的候选中，按优先级、再按质量评分选择，并记录选中的 source。

### 4.7 面向后续引擎的扩展性
为了不让 Factor / Risk / Backtesting / Portfolio / Regime 引擎推翻现有架构：
- **Point-in-time**：财务与宏观数据必须保存 `period_end`、`published_at`（公告/发布时间）、`knowledge_time`（本系统首次可得时间），回测只能使用 `knowledge_time <= 回测时点` 的数据，杜绝前视偏差。
- **复权**：bars 存原始未复权价格；拆股/分红等公司行为单独存 `ref.corporate_actions`，复权价格在查询或 curated 层计算。
- **幸存者偏差**：标的退市不删除，保留 `delisted_at` 与历史数据。
- 后续引擎各自使用独立 schema（`factor`、`risk`、`backtest`、`portfolio`、`regime`），只读消费 `curated`/`md`/`fund`/`macro`，不回写数据层。
- K 线主键统一为 `(instrument_id, source, interval, adjustment, bar_start_ts)`，周期采用统一枚举 `Interval`（1m/5m/15m/1h/1d/1w/1mo）。

## 5. 数据质量检测（必须）
缺失检测（结合交易日历）、重复检测、异常价格检测（跳变、非正价格、bid > ask、OHLC 不自洽）、时间戳检测（未来时间、乱序、非交易时段）、数据延迟检测、多源价格交叉验证。检测结果写入 `dq` schema，不静默丢弃数据。

## 6. 日志与异常
- 使用标准库 `logging`，统一在 `pqp.core.logging` 配置；关键事件（连接、断线、重连、权限失败、质量异常）必须记录，包含数据源与标的。
- 自定义异常位于 `pqp.core.errors`；凭证缺失抛出 `MissingCredentialsError`，消息中给出需要配置的环境变量名。

## 7. 数据库与迁移

- 本机 PostgreSQL 16（Homebrew，`brew services start|stop postgresql@16`），只监听 127.0.0.1。
- 数据库：`pqp`（正式）与 `pqp_test`（集成测试专用），角色 `pqp`（非超级用户），会话时区固定 UTC。
- 迁移只用 Alembic：`uv run alembic upgrade head`；测试库用 `uv run alembic -x db=test ...`。**禁止在命令行、shell 变量或日志中出现数据库 URL/密码**（会被回显）。修改模型后用 `uv run alembic revision --autogenerate -m "..."` 生成，人工审核后提交；`uv run alembic check` 必须无差异。
- **已应用到 `pqp` 的迁移文件禁止修改**，只能新增迁移。
- 约束/索引名不得超过 63 字符（PostgreSQL 会静默截断，有单元测试校验）。
- 集成测试只连接 `TEST_DATABASE_URL`，库名必须以 `_test` 结尾且不等于 `DATABASE_URL`，否则拒绝运行；测试数据使用 `ZZTEST*` 前缀与 `internal` 数据源，并在事务内回滚。

## 8. 常用命令

```bash
uv sync --all-extras              # 安装依赖
uv run pytest                     # 全部测试（integration 缺凭证会 skip）
uv run pytest tests/unit          # 仅单元测试
uv run pytest -m integration      # 仅集成测试（需要 TEST_DATABASE_URL）
uv run alembic upgrade head       # 迁移正式库
uv run alembic check              # 校验模型与数据库一致
uv run alembic -x db=test upgrade head   # 测试库（URL 取自 TEST_DATABASE_URL）
uv run mdata seed config/watchlist.seed.yaml [--dry-run]   # 导入/校验初始标的
uv run mdata instruments list|show|add|rename|delist|relist|delete
uv run mdata mappings add|close|verify
uv run mdata watchlist show [--history]|add|remove
uv run ruff check . && uv run ruff format --check .
uv run mypy src
```

## 9. 代码风格
- ruff 格式化与检查，行宽 100；mypy 严格模式检查 `src/`。
- 公共接口写类型注解；代码与注释使用英文，文档可用中文。
- 不写与周边风格不一致的过度注释。

## 10. 目标产品架构：云端 Web 应用（后续阶段实施，当前阶段只需保持兼容）

### 10.1 总体结构

```
手机 Chrome / 桌面 Chrome
        │ HTTPS (443) + WSS
        ▼
反向代理（TLS 终止、限流）── 唯一对公网开放的入口
        │ 内网
        ├─► 前端静态资源（React + TypeScript 构建产物）
        └─► API 服务（FastAPI：REST + WebSocket）
                 │ 内网
                 ├─► PostgreSQL（不暴露公网）
                 └─► Redis（不暴露公网；实时行情 pub/sub、会话/缓存）
                          ▲
后台服务（独立进程，持续运行，不依赖浏览器）
  ├─ 行情采集 worker（Longbridge 实时订阅、断线重连）
  ├─ 调度器（历史数据补齐、质量检测、交叉验证）
  └─ 后续：因子/风险/回测计算 worker
```

- **前后端分离**：前端只通过 HTTP API / WebSocket 访问后端，不直连数据库或数据源。
- **采集与展示解耦**：采集 worker 写入 PostgreSQL 并发布实时事件；API 服务订阅事件后经 WebSocket 推送给浏览器。浏览器关闭不影响采集和计算。
- 每类进程可独立启动、停止、重启和扩容；单个进程崩溃后由进程管理器自动拉起。

### 10.2 前端（React + TypeScript）响应式要求
- 移动优先（mobile-first）设计，同一套代码适配手机 Chrome 与桌面 Chrome。
- 手机端：单列布局、底部导航或折叠菜单、触控友好的按钮（≥ 44px）、图表简化并支持横屏/全屏查看、关键行情优先展示。
- 桌面端：多面板完整分析界面（行情表、多图表、数据质量、配置管理）。
- 实时数据通过 WSS 推送，断线自动重连并在界面显示连接状态与数据延迟。

### 10.3 环境与配置分离
- `APP_ENV = dev | test | prod`；同一份代码，不同环境只通过配置区分。
- `dev`：本机 `.env`；`test`：独立测试库；`prod`：**服务器环境变量或密钥管理服务**注入，生产环境不使用 `.env` 文件，不在镜像/仓库中保存任何秘钥。
- 所有外部地址（数据库、Redis、对外域名、CORS 白名单）均为配置项，代码中不得写死 `localhost`（测试除外）。
- 日志输出到 stdout/stderr，便于云端日志收集；生产环境禁止输出秘钥与完整 Token。

### 10.4 安全要求
- 全站 HTTPS / WSS，HTTP 自动跳转；启用 HSTS。
- 用户登录认证：密码使用强哈希（argon2 或 bcrypt）存储；登录失败限流；支持后续增加 TOTP 二次验证。
- 会话/Token：短期 access token + 可撤销的 refresh token，或服务端 Session；Cookie 使用 `HttpOnly`、`Secure`、`SameSite`；WebSocket 连接同样需要认证。
- PostgreSQL、Redis 只监听内网/本机，**不对公网开放端口**；数据库账号按最小权限划分（应用账号不是超级用户）。
- 数据源 API Key、券商凭证只存在于服务器端（环境变量或密钥管理服务），**绝不下发到浏览器**，前端代码与 API 响应中不得包含。
- 用户与认证数据使用独立 schema（预留 `auth`），审计日志使用独立 schema（预留 `audit`），append-only。

### 10.5 实盘交易授权（硬性要求）
- 实盘交易能力默认关闭，需要服务端配置显式开启。
- 交易权限与查看权限分离：登录后只能查看；执行交易需要**单独的二次授权**（例如重新输入密码或 TOTP），授权有效期短。
- 每笔订单在提交前必须展示风险确认（标的、方向、数量、价格、预估金额、风险检查结果），由用户明确确认；风控规则（单笔/单日上限、持仓集中度等）在服务端强制执行，前端不可绕过。
- 所有交易请求、授权、确认、结果写入 append-only 审计日志。
- 自动化策略下单（如未来启用）必须另行审批与限额，不得复用人工交易授权。

### 10.6 对当前阶段（Market Data Engine）的约束
当前阶段**不开发** API、前端、认证、部署代码，但实现时必须保证以后无需推翻：
- 实时行情订阅（Step 4）实现为**可在无界面后台进程中长期运行的服务类**；CLI 监控程序只是它的一个调用方，不能把订阅逻辑写在 CLI 里。
- 实时行情更新通过一个**事件发布接口**向外分发（当前可实现为进程内回调），以后可替换为 Redis pub/sub → WebSocket，而不改动采集逻辑。
- 支持优雅退出（SIGTERM）、断线重连、启动时从数据库读取监控列表并感知变化，适配进程管理器托管。
- 所有业务操作通过可复用的服务函数实现，保证后续 FastAPI 可直接调用。
- 本地 PostgreSQL 仅用于开发；所有连接信息来自配置，迁移（Alembic）同样适用于云端数据库。

