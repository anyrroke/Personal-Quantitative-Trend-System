# PersonalQuantPlatform 全项目开发路线图

- **版本：** v1，2026-11-21
- **目标日期：** 2027-02-14 前完成主要功能。项目供个人量化研究使用，不是商业产品。
- **用途：** 长期规划，说明全部 Phase 的范围、依赖和顺序。**当前进度不写在这里**，请看 [project-status.md](project-status.md)；问题清单在 [issue-register.md](issue-register.md)。
- **与历史编号的关系：** 路线图的 Phase 1–10 是**规划编号**，不替换、也不重命名项目中已有的历史编号，例如 CLAUDE.md 第 0 节中的 Phase 2、3A、3B、3B-R1、F2-2b，以及 P1、R-1、P2、F-1。第 2 节给出两套编号的对照。
  - 已有的审计记录全部保留在 `docs/audits/<历史编号>/`。
  - 早先的功能清单 R-1 至 R-14（`docs/audits/dev-reprioritization-2026-11-14/README.md` 第 2 节）保持有效，第 3 节给出它和路线图的对照。
  - **说明：** R-1 至 R-14 是功能编号，与 P2 内部的整改编号 R1、R2、R3 不是一回事。
- **约束：** CLAUDE.md 是最高开发规范。路线图把某项功能列入后续 Phase，**不等于**已经授权开发。CLAUDE.md 第 0 节的"禁止提前开发"仍然有效，每个 Phase 开始前都需要单独授权。

## 1. Phase 总览
| 路线图 Phase | 名称 | 主要内容 |
|---|---|---|
| Phase 1 | Infrastructure Foundation | 开发环境、uv、PostgreSQL 16（正式库 `pqp`、测试库 `pqp_test`）、Alembic、配置和密钥规范、日志、测试框架 |
| Phase 2 | Core Architecture | 统一领域模型、分层 schema（ref、raw、md、fund、macro、dq、curated）、Exchange Calendar、Instrument Registry、24 个初始标的 |
| Phase 3 | Market Data Infrastructure | 3A Provider Architecture；3B Historical Market Data & Data Quality；3C Longbridge + IBKR Broker Integration；3D Continuous Data Ingestion & Monitoring |
| Phase 4 | Fundamental & Macro Intelligence | SEC EDGAR 和 FRED 数据基础：R1 时点数据核心（含 F-1）、R2 生产采集调用链、R3 持久化与血缘、P2 集成 |
| Phase 5 | Quantitative Intelligence Engine | Market Momentum、Order Flow、Institutional Activity、Options Intelligence、Momentum Score、Entry Safety Score、Corporate Intelligence、Market Regime Detection |
| Phase 6 | Valuation & Bubble Detection | 估值体系、泡沫和过热检测（point-in-time 基本面和宏观数据） |
| Phase 7 | Backtesting & Strategy Validation | point-in-time 回测引擎，没有前视偏差；策略和评分参数的验证（目前参数为 UNVALIDATED） |
| Phase 8 | Portfolio & Risk Management | 组合分析与优化、风险引擎（波动率、流动性、集中度、回撤、相关性）、仓位和止损建议；交易执行必须满足 CLAUDE.md 10.5 的独立授权 |
| Phase 9 | Research Dashboard & Application | FastAPI 和 WebSocket 后端、React + TypeScript 响应式前端、认证、报告、自动化任务（CLAUDE.md 第 10 节） |
| Phase 10 | Deployment, Reliability & Final Acceptance | 分为两部分（2026-12-03 指令）：**Phase 10-L 本地部署与可靠性**（本地运行、持久化认证、监控、本地备份恢复、本地验收；2026-12-04 已实现，等待复审）和 **Phase 10-C 云端部署**（容器托管、HTTPS / WSS、公网、云端数据库、密钥管理；暂缓，未授权）。正式库灾难恢复演练仍单独授权 |

## 2. 路线图 Phase 与历史编号对照
| 路线图 | 历史编号和审计记录（保持原样） |
|---|---|
| Phase 1 | 历史 Phase 1（早于审计目录制度；`dev-reprioritization-2026-11-14` 记为"完成"） |
| Phase 2 | 历史 Phase 2（子阶段 A 和 B，迁移 0001–0003，提交 `af9cd57`） |
| Phase 3A | 历史 3A |
| Phase 3B | 历史 3B（yfinance）、3B-R、3B-R1、R1.1、R1.2、R1.2.1、3B-F1、F2-1、F2-2a、F2-2b-1/2/3/4、task-0004-readme-revoke（`docs/audits/phase3b-*`） |
| Phase 3C | 历史 3C（没有开始） |
| Phase 3D | 历史 3D（没有开始）。SEC 和 FRED 适配器已经在 P2 中实现，但保持 disabled，因此算作 Phase 4 的成果 |
| Phase 4 | P2 SEC EDGAR + FRED（`p2-sec-fred`）、项目检查（`project-review-2026-11-16`）、整改审查（`p2-remediation-review`）、R1（`p2-r1-implementation`）、R1 审查材料（`p2-r1-review-package`）、F-1（`p2-r1-f1-fix`）、R2 + R3 + 集成（`p2-phase-delivery`） |
| Phase 5（部分） | P1 Factor Library（Momentum Score、Entry Safety Score，`p1-factor-library-*`）、R-1 Scanner（`r1-scanner`） |
| Phase 6 | 第一轮复审要求 P1 整改；整改已完成，等待第二轮复审（2026-11-21，`docs/audits/phase-6-review-remediation/`） |
| Phase 7 | 已交付，等待独立复审（2026-11-22，`docs/audits/phase-7/`；Phase 6 第二轮复审尚未完成，两者隔离开发） |
| Phase 8–10 | 没有开始 |

## 3. 原功能清单 R-1 至 R-14 与路线图对照
| 原编号 | 模块 | 路线图 Phase |
|---|---|---|
| R-1 | 多股票扫描 | Phase 5（已由 R-1 Scanner 完成） |
| R-2 | Momentum Score | Phase 5（已由 P1 完成） |
| R-3 | Entry Safety Score | Phase 5（已由 P1 完成） |
| R-4 | Institutional Flow | Phase 5：Order Flow 和 Institutional Activity |
| R-5 | Options Intelligence | Phase 5：Options Intelligence |
| R-6 | Corporate Intelligence | Phase 4 提供数据基础，Phase 5 做分析 |
| R-7 | 风险与反证 | Phase 8；需要反证的部分也用于 Phase 5 和 6 |
| R-8 | 综合评级与建仓建议 | Phase 8 |
| R-9 | 实时与历史行情 | Phase 3C 和 3D |
| R-10 | 回测 | Phase 7 |
| R-11 | 报告、API、UI、自动化 | Phase 9 |
| R-12 | 数据供应商适配与评估 | Phase 3C；期权和资金流供应商在 Phase 5 之前决定 |
| R-13 | 组合管理与交易执行 | Phase 8；实盘交易必须满足 CLAUDE.md 10.5 |
| R-14 | 云端部署 | Phase 10 |
| R-15 | Early Opportunity Discovery Engine（2026-11-27 登记） | 独立的长期轨道 EOD，**没有授权开发**，见第 8 节 |
| R-16 | Extreme Selloff Reversal Options Strategy（ESROS，2026-11-27 登记） | 独立的策略研究轨道 ESROS-D1 至 D7，**没有授权开发**，排在当前 P2 和 Phase 6/7 复审之后，见第 9 节 |

## 4. 各 Phase 的范围与依赖
### Phase 3 — Market Data Infrastructure
- **3A Provider Architecture：** 能力接口、Registry、契约测试、统一错误。
- **3B Historical Market Data & Data Quality：** yfinance 历史行情、质量规则 bars-v2、准入（`load_bars`）、写锁、复权状态，以及 0004 提案和灾难恢复方案（F2 系列）。
- **3C Longbridge + IBKR Broker Integration**（P2 独立验收通过后的**下一项主要任务**，见第 5 节）。
- **3D Continuous Data Ingestion & Monitoring：** 常驻采集 worker、调度、心跳和看门狗、多源交叉验证、数据源健康监控、告警。依赖 3C，以及 Phase 4 的持久化（0005）。
  - **进展（2026-11-21）：** 内存版本已经完成（伪造数据源和伪造实时流），等待审查，记录在 `docs/audits/phase-3d/`。持久化仍然依赖 0004、0005 和灾难恢复的前置条件。

### Phase 4 — Fundamental & Macro Intelligence
- **R1：** 时点数据核心，包括事实身份、冲突、`as_of` 和 `known_at` 双时间查询、公开时间事件；F-1 数值规范化。
- **R2：** PitIngestionService、Registry 集成、限流、Retry-After、重试、原子采集单元、命令行。
- **R3：** 0005 v2 迁移提案、原始事实与标准化事实、fact_key 和 std_key、InputRef 血缘、内存仓储。
- **P2 集成：** 全量回归、一致性、无前视、性能和并发。
- **之后需要单独授权的事项：**
  - 0004 和 0005 落地：前置条件见第 6 节；
  - 数据库仓储、ORM 模型和权限矩阵；
  - SEC 和 FRED 的 live 验证与启用；
  - FMP 和 Alpha Vantage 的评估。

### Phase 5 — Quantitative Intelligence Engine
- **Market Momentum、Momentum Score、Entry Safety Score：** 计算库已有（P1），参数 UNVALIDATED，验证放在 Phase 7。
- **Order Flow、Institutional Activity、Options Intelligence：** 依赖数据供应商（Phase 3C 的 IBKR 和 Longbridge 评估，或付费供应商），并且必须区分真实、估算和缺失的数据。
- **Corporate Intelligence：** 用 Phase 4 的 SEC 数据做 Bull Case 和 Bear Case 双向分析。
- **Market Regime Detection：** 2026-11-21 依据用户的 Phase 5 指令，在 CLAUDE.md 中新增有限例外条款（E-10，**已于 2026-11-21 在 ChatGPT 独立审查中接受**）。已实现纯计算的分析和分类（`pqp.intelligence.regime`）。
- **Phase 5（2026-11-21）：正式 PASS。** 第一轮独立审查有条件通过（E-10 已接受），3 项 P1 整改在第二轮复审中通过（`docs/audits/phase-5-review-remediation/`）。内容： 多周期形态、机会识别、信号可信度、因子目录，以及市场和个股风险预警（R0–R4、提前识别分和确认分分开、新闻与事件分析、影响路径图、时点回放验证）。证据在 `docs/audits/phase-5/`。组合风险留给 Phase 8（DEFERRED）。

### Phase 6 — Valuation & Bubble Detection（P1 整改完成，等待第二轮复审）
- 2026-11-21 依据用户的 Phase 6 指令开始；CLAUDE.md 第 0 节新增 Phase 6 纯计算例外条款。只用合成数据，真实历史 PIT 估值验证受 E-19 和数据源授权限制。
- Phase 6 审查通过后，按用户指令直接进入 Phase 7（Backtesting & Strategy Validation）。

### Phase 6–10
依赖关系：Phase 6 依赖 Phase 4 和 5；Phase 7 依赖 Phase 4 的持久化和 Phase 5；Phase 8 依赖 Phase 7；Phase 9 依赖 Phase 5–8 的服务层；Phase 10 依赖 Phase 9 和灾难恢复。按 CLAUDE.md 第 0 节，这些都需要先修改规范并单独授权。

## 5. 下一阶段：Phase 3C — Longbridge + IBKR Broker Data Integration
**启动条件：** P2（路线图 Phase 4）通过 ChatGPT 独立验收，并获得用户对 Phase 3C 的开发授权和券商凭证。

**第一阶段：** 隔离的测试环境，只读模式。

**计划内容：**
1. Longbridge 行情接入
2. IBKR 行情接入
3. 实时行情测试
4. 历史行情测试
5. K 线数据测试
6. WebSocket 数据测试
7. 时间戳和时区验证
8. 价格和成交量交叉验证
9. 行情延迟分析
10. 数据缺失和数据质量验证
11. 数据源健康状态和故障处理
12. 接入现有 Provider Registry

**初期禁止：** 真实交易、下单、修改账户、操作正式数据库。**Phase 3C 的券商行情测试不与正式数据库迁移绑定。**

**进展（2026-11-21）：** 按正式开发指令，范围扩展为三个数据源：Longbridge、IBKR 和 **RockFlow（MCP，只读白名单）**。开发和自测已经完成，等待审查，记录在 `docs/audits/phase-3c/`。真实接口验证需要单独授权。

## 6. 正式数据库安全前置条件（任何正式库迁移之前都必须满足）
0004 和 0005 都**没有执行**。执行任何正式库迁移之前，必须依次完成：
1. 离线 age 私钥备份验证（F2-2b-4-3，目前 BLOCKED 或 DEFERRED）；
2. 加密数据库备份验证；
3. 完整的恢复演练；
4. 测试库上的升级和降级演练；
5. 获得用户的单独授权。

## 7. 开发节奏（2026-11-21 起）
- **流程：** 模块连续开发 → Claude 自测 → 当前 Phase 完整集成 → 完整交付包 → ChatGPT 独立审查 → 下一个 Phase。
- **P0：** 只停止受影响的操作，说明原因和影响范围。
- **P1：** 尽量在当前阶段内修复，并回归测试。
- **P2：** 登记到 issue-register 后继续开发。
- **始终不变的安全边界：**
  - 不读取 `.env` 或密钥；
  - 不访问正式数据库，不执行迁移；
  - 不调用真实的外部 API 或交易接口，除非获得单独授权；
  - 不执行 Git 操作，Git 目前冻结；
  - 不安装依赖；
  - 保留阶段审计记录和 SHA-256 清单。

## 8. 长期需求：Early Opportunity Discovery Engine（R-15，2026-11-27 登记）
- **完整需求：** [early-opportunity-discovery-engine.md](early-opportunity-discovery-engine.md)。
- **内容：** 全市场行业扫描（Industry Discovery）、早期成长公司发现、Bull/Bear 双向企业调查、独立的 Growth Potential Score、Market Expectation Gap、四类机会分类和 Early Opportunity Watchlist（保留失败案例，避免幸存者偏差和前视偏差）。
- **状态：** 只是登记需求，**没有实现，没有授权开发**。不放进 Phase 8，也不扩大当前 Phase 5/6/7 的整改、复审和联调范围。
- **建议：** 作为独立轨道 EOD（EOD-0 规范至 EOD-7 验证）。前置条件包括：Phase 6 和 Phase 7 正式 PASS、行业和全市场股票池等数据源的选型和授权、0004/0005 持久化及第 6 节的正式库前置条件。每个子阶段单独授权。
- **与现有评分的关系：** Growth Potential Score、Momentum Score、Entry Safety Score、Market Expectation Gap 互相独立，并列展示，不合并。

## 9. 策略研究：Extreme Selloff Reversal Options Strategy（ESROS，R-16，2026-11-27 登记）
- **完整设计：** [esros-strategy-design.md](esros-strategy-design.md)（中文名：极端放量急跌反转期权策略）。登记记录在 `docs/audits/esros-registration-2026-11-27/`。
- **内容：** 识别连续下跌后的恐慌性放量急跌，区分恐慌集中释放、机构派发、基本面恶化和系统性风险；七个分析模块（连续下跌、恐慌放量、反转确认、市场环境过滤、期权选择、风险管理、退出机制）；两个独立评分：反转概率评分（RPS，校准后的概率）和期权预期收益评分（OERS，按真实 ask/bid、IV、Theta 和费用计算），通过决策矩阵得出排除、不交易、观察或模拟候选的结论。
- **状态：** 只是登记设计，**没有实现，没有授权开发**。不改变当前 P2 开发顺序，不扩大 Phase 5/6/7 的整改、复审范围，不放进 Phase 8。
- **建议阶段（每个都需要单独授权）：** ESROS-D1 数据需求与技术设计 → D2 极端下跌及放量识别引擎 → D3 反转概率评分模型 → D4 历史期权链数据接入及合约筛选 → D5 历史期权回测引擎 → D6 模拟交易和退出机制 → D7 独立策略验收。
- **前置条件：** P2（Phase 4）正式验收；Phase 6、Phase 7 复审结论；期权和日内数据源的选型与授权（L-14）；D4 起的持久化依赖 0004/0005 和第 6 节的正式库前置条件；开工前在 CLAUDE.md 第 0 节新增 ESROS 有限例外条款并获批准。
- **与现有模块的关系：** 只读取 Momentum Score、Entry Safety Score、`regime-v1` 和（将来的）Corporate Intelligence 的输出作为特征或排除条件，**不修改它们**；期权回测以新引擎版本或独立模块扩展 Phase 7，不改动已交付的股票回测引擎。期权定价等通用部分与路线图 Phase 5 的 Options Intelligence 等将来的期权模块可能有重叠，在 ESROS-D1 时评估边界（ES-19）。
- **问题：** ES-01 至 ES-22，见 [issue-register.md](issue-register.md) 的 ES 节。
