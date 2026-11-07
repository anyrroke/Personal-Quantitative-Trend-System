# PersonalQuantPlatform — 架构规范（CLAUDE.md）

本文件是本仓库的最高开发规范。任何代码变更都必须遵守；与本文件冲突的需求须先提出、确认后修改本文件，再改代码。

## 0. 项目定位与阶段

个人量化平台。按阶段推进，**每个阶段只做该阶段范围内的事**：

| 阶段 | 内容 | 状态 |
|---|---|---|
| Phase 2 | Market Data Engine（数据接入层） | 进行中 |
| 后续 | Factor Engine / Risk Engine / Backtesting Engine / Portfolio Optimization / Market Regime Detection / 前端 | 未开始，**禁止提前开发** |

当前阶段内的步骤（Step 0 ~ 9）每完成一步必须：运行测试 → 全部通过 → 汇报 → 等待确认后再进入下一步。

## 1. 硬性规则（不可违反）

1. **绝不伪造行情/财务数据。** API Key、权限、网络缺失时，明确报告"缺少什么、如何配置"，不得用模拟数据冒充真实数据。单元测试中人工构造的输入只能存在于 `tests/`，必须标注为测试数据，**永不写入生产数据表**。
2. **不假设 API 有权限。** 每个数据源必须实现 `verify()` 实际调用验证，结果记录到 `provider_status`。
3. **不得硬编码监控列表、标的代码映射、数据源优先级。** 这些都是数据库中的可配置数据；YAML 种子文件仅用于初始导入。
4. **业务模块不得直接 import 某个数据供应商的 SDK 或 Provider 实现。** 只能依赖 `pqp.core` 中的统一模型和 `pqp.market_data.providers.base` 中的抽象接口。
5. **所有时间一律 timezone-aware UTC 存储**（PostgreSQL `timestamptz`）。交易所本地时间只在展示层和日历计算中转换。禁止 naive datetime。
6. **秘钥只从环境变量 / `.env` 读取**，`.env` 不入库；日志、异常、`repr` 中不得输出秘钥（统一用 `pydantic.SecretStr`）。
7. 每个模块完成后先跑 `uv run pytest`，通过后再继续。

## 2. 技术栈

- Python **3.11**，依赖与虚拟环境由 **uv** 管理（`uv sync`、`uv run ...`）
- pandas、SQLAlchemy 2.x（ORM + Core）、Alembic（迁移）、psycopg 3
- PostgreSQL（主存储）；Redis 后续需要时再接入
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
└── cli/             # 命令行入口
tests/unit/          # 纯逻辑测试，无网络、无数据库
tests/integration/   # 真实 API / 真实数据库；缺凭证时 skip 并说明缺什么
```

依赖方向（只允许自上而下）：

```
cli → market_data.{realtime,history,quality,priority} → providers.base / instruments / calendar / storage → core
providers.<vendor> → providers.base → core
```

`core` 不依赖任何其它 `pqp` 子包。各 `providers.<vendor>` 之间互不依赖。

## 4. 架构要求

### 4.1 模块化与可替换数据源
- 每个数据源是 `providers/<vendor>.py` 中的一个类，实现一个或多个能力接口：`QuoteStreamProvider`、`HistoryProvider`、`FundamentalsProvider`、`MacroProvider`、`FilingsProvider`。
- Provider 通过注册表（registry）按名称发现与实例化，业务代码按"能力"请求 Provider，而不是按供应商名。
- Provider 只负责：取数 → 保存原始响应 → 转换为统一模型。不做选优、不做跨源逻辑。
- 数据源必需的第三方 SDK 作为 optional extras 安装，缺失时该 Provider 报告"不可用"，不影响其它模块。

### 4.2 Instrument Registry
- 内部统一主键 `instrument_id`（代理键），所有业务表通过它关联标的，**不使用供应商代码作为外键**。
- `asset_type` 区分：`STOCK` / `ETF` / `INDEX`（后续可扩展 FUTURE、OPTION、FX、CRYPTO 等）。
- 标的属性：规范代码（canonical symbol，如 `BRK.B`）、市场（`US`、`HK`…）、主上市交易所（MIC，如 `XNAS`、`XNYS`、`ARCX`）、币种、名称、上市/退市日期、状态。
- `symbol_mappings`：(instrument_id, data_source, vendor_symbol, valid_from, valid_to)。示例：`BRK.B` → Longbridge `BRK.B.US` / yfinance `BRK-B`；`SOX` → yfinance `^SOX`。代码映射带有效期，以支持改名、换代码。
- 监控列表（watchlist）是独立实体，引用 instrument_id，可动态增删，运行中的程序须能感知变化。

### 4.3 Exchange Calendar
- 统一封装在 `pqp.calendar`，其它模块不得直接调用 pandas_market_calendars。
- 必须正确处理：常规交易时段、盘前（04:00–09:30 ET）/ 盘后（16:00–20:00 ET）、夏令时切换、节假日、提前收盘（如感恩节次日 13:00 收盘）。
- 对外接口返回 UTC 时间；提供 `session_of(ts) → PRE / REGULAR / POST / CLOSED`、`is_trading_day`、`expected_bar_timestamps(interval, start, end)`（供缺失检测使用）。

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
- K 线主键统一为 `(instrument_id, source, interval, bar_start_ts)`，周期采用统一枚举。

## 5. 数据质量检测（必须）
缺失检测（结合交易日历）、重复检测、异常价格检测（跳变、非正价格、bid > ask、OHLC 不自洽）、时间戳检测（未来时间、乱序、非交易时段）、数据延迟检测、多源价格交叉验证。检测结果写入 `dq` schema，不静默丢弃数据。

## 6. 日志与异常
- 使用标准库 `logging`，统一在 `pqp.core.logging` 配置；关键事件（连接、断线、重连、权限失败、质量异常）必须记录，包含数据源与标的。
- 自定义异常位于 `pqp.core.errors`；凭证缺失抛出 `MissingCredentialsError`，消息中给出需要配置的环境变量名。

## 7. 常用命令

```bash
uv sync --all-extras              # 安装依赖
uv run pytest                     # 全部测试（integration 缺凭证会 skip）
uv run pytest tests/unit          # 仅单元测试
uv run ruff check . && uv run ruff format --check .
uv run mypy src
```

## 8. 代码风格
- ruff 格式化与检查，行宽 100；mypy 严格模式检查 `src/`。
- 公共接口写类型注解；代码与注释使用英文，文档可用中文。
- 不写与周边风格不一致的过度注释。
