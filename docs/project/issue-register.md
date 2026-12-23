# PersonalQuantPlatform 项目问题登记表

**截至：** 2026-12-04（新增第 P8、P9、P10 节）

本表是全项目的统一入口，汇总所有尚未关闭的问题和技术债：
- **A 部分：** P2 阶段登记表（`docs/audits/p2-phase-delivery/issue-register.md`）的全部 16 项，编号不变；
- **B 部分：** P2 之前各阶段记录中尚未关闭的问题。来源主要是 `project-review-2026-11-16` 第 3 节、`dev-reprioritization-2026-11-14`、各阶段的 NEXT_STEP，以及灾难恢复记录。

原始记录都保留在各自的审计目录中，本表只做汇总，不替代原始记录。

- **级别：**
  - **P0**：必须停止受影响的操作；
  - **P1**：在当前阶段内修复；
  - **P2**：登记后继续开发；
  - **RISK**：用户已知并接受的项目级风险。
- **状态：** OPEN（未解决）、CLOSED（已修复并有测试）、ACCEPTED（设计选择，等待审查方确认）、BLOCKED（受授权或外部条件限制）、DEFERRED（用户决定延后）。

**目前没有 OPEN 状态的 P0。**

## A. Phase 4（P2）问题（来源：`p2-phase-delivery/issue-register.md`）
**I-05 和 I-07 是 ChatGPT 集中审查的重点。**

| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| I-01 | P1 | CLOSED | `records(known_at)` 会列出晚于 known_at 才获知的观察 | 已修复，`test_p2_boundaries` |
| I-02 | P1 | CLOSED | SEC 的 JSON 小数先转成 float | 已修复，`decode_json` 直接解析为 Decimal |
| I-03 | P1 | CLOSED | 夏令时边界：切换日缺测试；回拨那一小时有歧义，没有取较晚的时间 | 已修复，有 SEC 和 FRED 的切换日测试 |
| I-04 | P1 | CLOSED | SEC 按请求限流的缺口（N1） | 已修复，共享限流器、每次请求都获取许可 |
| **I-05** | P2 | **ACCEPTED（审查重点）** | 数据指纹不包含原始写法和 payload | 等 ChatGPT 确认这个设计选择 |
| I-06 | P2 | OPEN | 记录 ID 依赖 `str(date)` 的表示形式，只取 128 位 | 落库时改成规范化 JSON，身份规则升级为 `fact-id-v3` |
| **I-07** | P2 | **OPEN（审查重点）** | 公开时间事件的身份规则：内存 store 每次观察都追加一个事件，0005 的唯一键是 (accession, published_at, basis) | 落库后以 0005 为准，store 从仓储加载 |
| I-08 | P2 | BLOCKED | 没有数据库仓储、ORM 模型和权限矩阵（权限矩阵会被渲染进冻结的 0004） | 0004 和 0005 获批之后实施 |
| I-09 | P2 | BLOCKED | 0005 v2 没有在 PostgreSQL 上执行过 | 获批后在测试库演练升级、降级、再升级 |
| I-10 | P2 | OPEN | `mdata pit ingest-*` 只写内存 | 依赖 I-08 |
| I-11 | P2 | OPEN（**Phase 3C 已实施修复；Phase 3D 增加了引擎层面的绑定和测试；等待独立验收**） | `RateLimiter` 中的 asyncio.Lock 绑定事件循环 | 2026-11-21：限流器在跨事件循环使用时立即抛出 LimiterLoopError；明确说明不支持多进程（C-13）；有测试（`tests/unit/p3c/test_contract_routing.py`）。按要求不标为已关闭 |
| I-12 | P2 | OPEN | 冲突一旦登记就无法解除（没有复核放行流程） | 不在 P2 范围内，可以参照 0004 中 dq.reviews 的模式 |
| I-13 | P2 | OPEN | 持久配额只在内存中执行，重启后重新计数 | 等 0004 的配额表 |
| I-14 | P2 | OPEN | SEC 和 FRED 的真实接口没有验证 | 单独授权：凭证、`pytest --live`、修改 providers.yaml |
| I-15 | P2 | OPEN | `DerivedValue.inputs` 仍然保留，用于兼容 | 调用方迁移到 `lineage` 之后删除 |
| I-16 | P2 | OPEN | 性能只在合成数据上粗测过 | 启用 SEC 后用真实数据量复测 |

## B. P2 之前的遗留问题（尚未关闭）
| ID | 级别 | 状态 | 问题 | 来源 |
|---|---|---|---|---|
| L-01 | RISK（高） | DEFERRED | 没有备份，也没有灾难恢复能力：正式库和全部代码都只在这台 Mac 上；Git 冻结，Phase 3 及以后的代码都没有提交（最后提交 `af9cd57`） | project-review 第 3 节第 1 项；dev-reprioritization 第 3 节 |
| L-02 | RISK | BLOCKED → DEFERRED | F2-2b-4-3 离线 age 私钥副本验证：没有接入离线介质，也没有记录路径。**这是正式库迁移的前置条件** | `phase3b-f2-2b-4-3` |
| L-03 | RISK | DEFERRED | F2-2b-4-1、4-2、4-4、4-5 灾难恢复演练没有开始；F2-2b-3 没有做过真实恢复；b2 执行器（在一致性快照中运行 pg_dump）没有实现；正式备份 NOT EXECUTED | `phase3b-f2-2b-*`、dev-reprioritization 第 3 节 |
| L-04 | P2 | OPEN | F2-2b-2 v3 的最终验收审计建议 PASS，但记录中没有用户的书面确认 | `phase3b-f2-2b-2-final-acceptance`、project-review 第 1 节 |
| L-05 | RISK（高，对实际使用而言） | BLOCKED | 迁移 0004 冻结：应用账号 `pqp_app` 只由 0004 创建，所以任何功能都还不能以应用身份在正式库上运行；0005 也被连带阻塞 | project-review 第 3 节第 2、5 项；dev-reprioritization 4.1 |
| L-06 | P2 | BLOCKED | 171,116 行复权状态回算没有执行，MRNA 仍为 SUSPECT（受限任务） | project-review 第 3 节第 2 项 |
| L-07 | P2 | OPEN | P1 Factor Library 的全部参数都是 UNVALIDATED（包括按 √时间推导的 ATR 波动率下限表），需要 Phase 7 回测验证 | `p1-factor-library-impl`；project-review 第 3 节第 4 项 |
| L-08 | P2 | OPEN | P1、R-1、P2 都只在合成数据和 pqp_test 上验证过，正式库扫描和评分是 NOT TESTED | `r1-scanner/NEXT_STEP.md`；project-review |
| L-09 | P2 | OPEN | 功能限制：东京、香港等有午休的市场不支持（UNSUPPORTED_CALENDAR）；指数不能评分（价格口径为 NONE）；yfinance 是非官方接口，没有 SLA | `r1-scanner`；project-review 第 3 节第 7 项 |
| L-10 | P2 | OPEN（部分处理） | CLAUDE.md 已经过时：第 0 节阶段表没有记录 P1、R-1 的验收和 P2 的状态，第 3 节代码结构中没有 factors、scanner、pit、fundamentals、macro、ingestion。2026-11-21 已加入项目文档入口和阶段对照，代码结构一节仍未更新 | project-review 第 3 节第 6 项 |
| L-11 | P2 | OPEN | F2-2a、F2-2b-1、task-0004 等目录中的 NEXT_STEP 仍写着当时"等待验收"的状态；之后的验收决定没有回写（按规定不改写历史，可以追加"验收记录"一节，需要授权） | project-review 第 1 节 |
| L-12 | P2 | OPEN | 依赖 Git 的测试 `test_audit_evidence_sanitized.py::test_scanned_set_includes_git_ignored_evidence` 在 Git 冻结期间一直是 NOT TESTED | 各阶段的 test-results |
| L-13 | P2 | OPEN | 解析测试用的不是真实录制的响应（SEC、FRED 的接口结构没有和真实数据核对；FRED 序列只核对过文档） | project-review 第 3 节第 3、8 项 |
| L-14 | P2 | OPEN | 期权和资金流的数据供应商还没有决定，这是路线图 Phase 5 中 Order Flow、Institutional、Options 的关键路径 | dev-reprioritization 4.2；project-review 第 5 节 |
| L-15 | P2 | OPEN | 按原范围在 2027-02-14 前完成，风险高（剩下的功能大多依赖供应商决定或被禁止提前开发的引擎） | project-review 第 4 节 |

## C. Phase 3C 问题（来源：`docs/audits/phase-3c/issue-register.md`）
| ID | 级别 | 状态 | 问题 |
|---|---|---|---|
| C-01 | P1（启用前） | BLOCKED | Longbridge SDK 的时间戳时区约定和分钟线的时间语义没有用真实数据核实 |
| C-02 | P1（启用前） | BLOCKED | IBKR Web API 中未核实的字段代码，以及 history 返回的时间语义 |
| C-03 | P1（安全） | BLOCKED | RockFlow 没有服务端只读权限，只能在客户端隔离；真实接入需要独立进程和单独授权 |
| C-04 | P2 | BLOCKED | rockflow 不在 `ref.data_sources` 中（需要迁移） |
| C-05 | P2 | OPEN | ibkr 的限流配置是按 TWS 写的；Web API 是每秒 10 次 |
| C-06 | P2 | OPEN | Web API 本地网关的 TLS 证书配置没有接入 |
| C-07 | P2 | OPEN | IBKR 实时推送没有实现 |
| C-08 | P2 | OPEN | Longbridge OAuth 2.0 没有接入 |
| C-09 | P2 | OPEN | 没有实时流的监管和重连循环 |
| C-10 | P2 | OPEN | 港股和 A 股的午休日历不支持 |
| C-11 | P2 | OPEN | 期权数据没有规范化模型（属于 Phase 5） |
| C-12 | P2 | BLOCKED | 质量问题和交叉验证结果没有持久化 |
| C-13 | P2 | OPEN | 限流器只在单进程内有效 |
| C-14 | P2（过程问题） | FIXED | 有一个测试意外连接了本机 7497 端口（被拒绝）；已经加入网络保护 |
| C-15 | P2 | OPEN | RockFlow 的行情类型未知，无法参与交叉验证 |
| C-16 | P2 | OPEN | RockFlow 工具的参数和返回结构没有核实 |

## D. Phase 3D 问题（来源：`docs/audits/phase-3d/issue-register.md`）
| ID | 级别 | 状态 | 问题 |
|---|---|---|---|
| D-01 | P1 | FIXED | 关闭可能挂起（Python 3.11 `wait_for` 的取消竞态）；已改用 `cancel_and_wait` 和 `asyncio.timeout` |
| D-02 | P1 | FIXED | 事件总线关闭时丢弃已经排队的事件 |
| D-03 | P2 | OPEN | 实时推送的报价没有携带时间戳来源（关联 C-01） |
| D-04 | P2 | OPEN | 重复检测的内存窗口有上限 |
| D-05 | P2 | BLOCKED | 所有状态只在内存中，没有持久化 |
| D-06 | P2 | OPEN | 没有按 provider 单独设置的并发配额 |
| D-07 | P2 | OPEN | "连上了但没有行情"的检测不看交易时间 |
| D-08 | P2 | OPEN | 恢复后的 K 线回补没有按 bar_start_ts 去重 |
| D-09 | P2 | OPEN | 只支持单进程、单事件循环（关联 C-13） |
| D-10 | P2 | OPEN | 测试依赖真实的短时间间隔，高负载下可能偶发失败 |

## E. Phase 5 问题（来源：`docs/audits/phase-5/issue-register.md`）
本阶段没有 P0。A 到 D 部分中尚未关闭的问题都保留不变。

| ID | 级别 | 状态 | 问题 | 证据 / 后续 |
|---|---|---|---|---|
| E-01 | P1 | FIXED | 新闻关键词只检查左侧词边界："ban" 会匹配到 "central bank"，并且被当成强烈利空；"rate cut" 会同时计为利多和利空；"raise" 和 "raises" 会重复计数 | 改为整词或词干加屈折后缀匹配，并按出现位置去重；较短的线索包含在较长的相反短语中时不计入。`test_news_impact_confidence.py::test_whole_word_matching_regression` |
| E-02 | P1 | FIXED | 单一极端指标被加权平均稀释：在 HIGH_VOL 场景中，VIX 从 16 升到 34，大盘风险仍然是 R0 | 新增单项下限：任意组件风险值 ≥ 0.8 时，R0 提升为 R1（只到 WATCH，R2 及以上仍然需要多因子共同支持）。`test_risk.py::test_single_extreme_indicator_raises_watch_only`；8 个种子的结果见 `evidence/validation-report.txt` 第 3 节 |
| E-03 | P1 | FIXED | 回放统计口径不一致：事件窗口开始前就已经在报警的预警段，被算作"检出事件"，同时又被算作误报 | 命中改为按"预警段与事件窗口是否重叠"判断，提前天数最多计到窗口长度。另外新增"预警天数占比"，避免一直报警的信号显得很准。`test_replay.py::test_metrics_are_well_formed` |
| E-04 | P2 | BLOCKED | **用真实历史数据回放风险预警没有执行**：本阶段不访问网络，也不访问正式数据库，没有获得批准的历史数据源 | 获得授权后，用只读的历史数据运行 `replay`（至少覆盖几次大回撤和若干次没有发生大回撤的高波动期）。在那之前，不对外宣称任何准确率 |
| E-05 | P2 | BLOCKED | 没有接入真实新闻源，新闻模块只用模拟新闻测试 | 需要批准新闻数据源，并评估许可条款 |
| E-06 | P2 | DEFERRED → 代码已实现（2026-12-03），等待复审 | 组合风险评分 | Phase 8 `pqp.portfolio.limits` 提供组合风险等级 R0–R4（`docs/audits/phase-6-7-8-development-and-final-review/`）；Phase 5 的 `portfolio_risk` 存根保持 DEFERRED 不变。真实持仓需要用户提供，不访问券商账户 |
| E-07 | P2 | OPEN | 全部阈值和权重都是 UNVALIDATED（mtf、regime、risk、opportunity、confidence），信号一律标为 UNVERIFIED_SIGNAL | 在 Phase 7 做历史校准和样本外验证 |
| E-08 | P2 | BLOCKED | 估值、期权动量、Order Flow、Institutional Activity 的数据都不可用 | 估值依赖 SEC 或基本面数据源启用（目前是 disabled）；期权和资金流需要选定供应商。目前只把缺失作为风险证据列出 |
| E-09 | P2 | OPEN | 新闻分类基于规则：只支持英文关键词，不处理否定（例如 "no rate cut"），没有语义理解，实体识别依赖调用方提供的别名表 | 以后改进，并在新闻样本集上做人工标注评估 |
| E-10 | P1 | **ACCEPTED（2026-11-21 ChatGPT 独立审查接受；范围不扩大）** | **规范变更：** CLAUDE.md 原来禁止提前开发 Market Regime Detection 和 Risk Engine。本阶段依据用户的 Phase 5 指令和补充要求，在第 0 节新增了一个范围很窄的"有限例外"条款，内容是纯计算、不是 Phase 8 的 Risk Engine、不做仓位和止损 | `evidence/claude-md-diff.txt`（哈希从 `4df42c5a…` 变为 `9afc4512…`）。需要审查方和用户确认 |
| E-11 | P2 | OPEN | 合成场景的局限：指数噪声按 20 天一段去均值，路径比真实市场平滑；场景中只有 1 个事件。大规模标的的回放性能没有测量（132 个日期约 1.8 秒） | 留给 E-04 的真实数据验证 |
| E-12 | P2 | OPEN（部分修复） | 基准原来写死为 SPX，**已改为由 `MarketInput.benchmark` 配置，并传递给风险评分**（`test_risk.py::test_market_risk_uses_the_configured_benchmark`）。但 NDX、RUT、DJI 和防御板块代码仍然是代码中的默认标签 | 以后改为从配置或注册表读取（与 CLAUDE.md 第 1 节第 3 条的精神一致） |
| E-13 | P2 | OPEN | `RiskAlertBook` 和 `EventBook` 只保存在内存中，没有持久化（关联 D-05） | 持久化依赖 0004/0005 和灾难恢复的前置条件 |
| E-14 | P2 | OPEN | 机会识别规则主要依据日线。5m 和 15m 的形态已经计算出来，但规则中只用到了 1h 的量能 | 以后加入日内规则（需要先评估实时数据） |
| E-15 | P2 | OPEN | Regime 的 TRENDING_DOWN 需要 20 日收益为负，所以在熊市反弹中可能暂时不成立（在合成 BEAR 场景的种子 5 中观察到）。这时 primary 仍然是 RISK_OFF | 属于规则的设计取舍，在 Phase 7 评估 |

### E（续）：Phase 5 审查整改 R1（来源：`docs/audits/phase-5-review-remediation/issue-register.md`）
E-04、E-05、E-08 继续 BLOCKED，未经批准不得接入真实数据源；E-12、E-13、E-09、E-11 保留。

| ID | 级别 | 状态 | 问题 | 整改 / 后续 |
|---|---|---|---|---|
| E-16 | P1 | **FIXED（2026-11-21 第二轮独立复审通过）**（P1-A） | 指标的历史长度与名称不符：`_index_obs` 只要求 210 根数据，却输出 `drawdown_252`；VIX 只要求 30 根数据，却输出 `percentile_252`。同类问题：`stock_risk` 只要求 60 根数据，就计算"距 1 年高点的回撤"（使用 252 根窗口） | 每个指标单独设置最低历史长度：`regime.INDEX_MIN_BARS` 和 `VIX_MIN_BARS`；个股为 `risk.DRAWDOWN_WINDOW = 252`。历史不足时返回 INSUFFICIENT_HISTORY，其他指标照常计算。因子目录升级到 catalog-v1.1，列出每项观测的最低历史长度，并由 `check()` 核对。测试：`test_review_remediation.py` 的 P1-A 部分（29/30/210/251/252 根数据的边界、覆盖率、评分不把缺失当作正常） |
| E-17 | P1 | **FIXED（2026-11-21 第二轮独立复审通过）**（P1-B） | E-02 原始问题缺少独立的回归测试：原来的测试依赖 HIGH_VOL 合成场景中同时出现的其他风险信号 | 新增 VIX 单项观察下限 `risk.VIX_WATCH_LEVEL = 30.0`（**UNVALIDATED 先验**）：VIX ≥ 30 时，R0 提升为 R1（WATCH），最高只到 R1；数据不足时不适用。`RiskScore.floor_reasons` 记录提升的原因。测试直接构造 RegimeReport：VIX = 34，其余组件中性或部分缺失 → R1；VIX = 45 或 80 → 仍然是 R1；VIX = 29.9 → R0。**不宣称 VIX 单一指标能预测暴跌** |
| E-18 | P1 | **FIXED（2026-11-21 第二轮独立复审通过）**（P1-C） | 风险等级与复核状态没有绑定：`RiskAlertBook.update` 的默认 action 是 NONE，R3/R4 也会显示 NONE；`LEVEL_ACTION` 中缺少 R3/R4 | 映射补全为 R0→NONE、R1→WATCH、R2→CAUTION、R3/R4→REDUCE_RISK_REVIEW；数据不足→WATCH。`default_action()`：显式传入的状态只能提高、不能降低默认状态。EXIT_THESIS_INVALIDATED 优先级最高并且会保持：之后没有显式传入状态的更新都保留它，保持期间不会自动解除，只有显式传入新状态才能清除；即使等级是 R0，也会新建预警。测试：P1-C 部分（市场和个股分别生成预警，以及升级、降级、解除、重新出现的状态变化） |
| E-19 | P2 | OPEN（新增） | 宏观数据的时点语义不完整：regime 只按"观测日期不晚于交易所本地 as_of 日"过滤，没有 observation_date、published_at、known_at 和 vintage | **在用真实历史数据回放之前必须补齐**（结合 P2 的 PIT 存储），否则会有宏观数据的前视偏差。在此之前，不得用 regime 或风险评分对真实宏观数据做回放结论 |
| E-20 | P2 | OPEN（新增） | 预警解除后，如果再次出现风险，旧记录直接被新记录替换，没有归档已解除预警的历史 | 在持久化方案中加入只追加的归档；在此之前，调用方需要自行保存 RESOLVED 记录 |

## V. Phase 6 问题（来源：`docs/audits/phase-6/issue-register.md`）
本阶段没有 P0。E 系列中的 P2、BLOCKED、DEFERRED 问题以及 I、C、D 系列历史问题全部保留；E-08 保持 BLOCKED（真实估值数据没有授权）。

| ID | 级别 | 状态 | 问题 | 证据 / 后续 |
|---|---|---|---|---|
| V-01 | P1 | FIXED（复审确认有效） | P2 PIT 适配器起初使用了 `PitValue.known_at`。这个字段是**查询**的获知截止时间，默认查询时为 None，导致所有经适配器接入的 P2 数据都会被误判为"缺少 known_at" | 改为使用观测本身的获知时间 `version.retrieved_at`；P2 冲突结果直接拒绝。测试：`test_contract_pit.py::test_adapter_from_p2_pit_value`、`test_adapter_refuses_p2_conflicts` |
| V-02 | P1 | FIXED（复审确认有效） | 安全边际的区间边界存在浮点误差：`80/100 − 1 = −0.19999999999999996`，价格恰好低于 Base 20% 时没有被判为 UNDERVALUED | 溢价改为按 `(price − base)/base` 计算。测试：`test_margin_of_safety_bands[80.0-UNDERVALUED]` 和 `[115.0-FAIRLY_VALUED]` |
| V-03 | P1 | FIXED（复审确认有效） | 测试缺口：变异检查发现，把反证（支持组件）的作用完全关闭后，测试仍然全部通过 | 新增 `test_counter_evidence_actually_reduces_bubble_risk`：同一家公司、风险组件完全相同时，有确认支持证据的评分必须更低，并验证评分公式。见 `evidence/mutation-check.txt` |
| V-04 | P1 | **ACCEPTED（ChatGPT 独立复审接受）** | **规范变更**：CLAUDE.md 第 0 节新增 Phase 6 估值纯计算例外条款（`src/pqp/valuation/`，只依赖标准库和 `pqp.core`，不涉及交易、数据库或真实数据源） | `evidence/claude-md-diff.txt`。需要审查方确认 |
| V-05 | P2 | BLOCKED | **没有做过真实历史 Point-in-Time 估值验证**：E-19（宏观数据时点语义）未解决，也没有获得批准的真实财务和价格历史数据 | 需要补齐 E-19，并获得数据源授权，之后才能用真实数据做时点估值验证 |
| V-06 | P2 | BLOCKED | 没有真实的财务、同行、历史倍数和一致预期数据（SEC 和 FRED 为 disabled，付费数据源没有授权），全部使用合成数据 | 需要单独授权（关联 E-08） |
| V-07 | P2 | OPEN | 全部阈值、权重和默认参数都是 UNVALIDATED | 在 Phase 7 校准 |
| V-08 | P2 | OPEN | DCF 的简化：亏损年份不计税收抵扣，但也没有亏损结转；税率是常数；没有年中折现；没有单独处理股权激励；净债务不包括少数股东权益、优先股和租赁；WACC 由调用方输入（没有 CAPM 推导） | 以后改进，改动需要发布新的规则版本 |
| V-09 | P2 | OPEN | 同行可比性只按行业、商业模式、货币三个字符串是否完全一致判断；没有按规模或增长调整；只用中位数；Forward EPS 只能由调用方提供（没有一致预期数据源） | 以后改进，并需要数据源 |
| V-10 | P2 | OPEN | 泡沫分析中的定性反证只能由调用方提供，没有新闻或语义分析（关联 E-05、E-09） | 以后改进 |
| V-11 | P2 | OPEN | PitView 只使用三个期间（当前期、上一期、更早一期），没有季度季节性处理；"所有期间必须是同一种类型（年度或 TTM）"只写在文档中，代码没有强制检查 | 以后增加期间类型字段并强制检查 |
| V-12 | P2 | OPEN | 估值结果没有持久化；`backtest_record` 只是接口 | 持久化依赖 0004/0005 和灾难恢复前置条件；回测在 Phase 7 |
| V-13 | P2 | OPEN | 退出倍数不支持 PB 和 PEG | 以后再做 |
| V-14 | P2 | OPEN | 没有汇率换算：货币不同的同行一律 NOT_COMPARABLE | 以后需要汇率数据源 |

### V（续）：Phase 6 复审整改（来源：`docs/audits/phase-6-review-remediation/issue-register.md`）
V-05 至 V-14、E-19、E-08、E-04、E-05、E-06 以及 I、C、D 系列的状态都没有变化。

| ID | 级别 | 状态 | 问题 | 证据 / 处理 |
|---|---|---|---|---|
| V-15 | P1 | **FIXED**（复审 P1-A） | `Datum.observation_date` 没有参与时点过滤：`_proof()` 只检查 known_at、published_at 和数据质量，观测日期晚于 as_of 的字段仍会被使用，只要它所在期间的 period_end 合规 | `_proof()` 增加检查：observation_date 晚于 as_of.date() 时返回 FUTURE，对所有 Datum（财务和市场数据）都适用。测试：`test_review_remediation.py` 中 P1-A 部分的 8 项（共 11 个用例）。变异测试见 `evidence/mutation-check.txt`（P1A：8 项失败） |
| V-16 | P1 | **FIXED**（复审 P1-B） | 数值输入没有全面拒绝 NaN 和 ±Infinity：NaN 在普通的大小比较中总是返回 False，所以原来的范围检查拦不住它 | 新增 `types.finite()` 和 `check_finite()`（基于 `math.isfinite`），在以下位置检查：`Datum.value`、`MultipleObservation.value`、`Peer.multiples`、`SupportEvidence.strength`（构造时直接拒绝）；DCFAssumptions 的全部浮点参数和路径中的每个元素（返回 INVALID_INPUT，并且在范围检查之前进行）；DCF 的基础输入和中间、最终结果；倍数、隐含价格、退出倍数、历史分位、安全边际、模型一致性、泡沫组件和评分、Overvaluation、Valuation Score。无效数值一律不会被替换为 0。测试：P1-B 部分的 18 项（共 52 个用例）。变异测试：45 项失败 |
| V-17 | P2 | OPEN | 只有一种估值方法时，模型一致性返回 1.0（说明文字写的是"无法评估"），可能让人误以为方法之间高度一致 | 以后改为返回 None 或单独的状态，并让置信度体现"一致性无法评估" |
| V-18 | P2 | OPEN | CURRENT 模式下，缺少 known_at 的历史倍数仍会被使用（只加 HISTORY_KNOWN_AT_MISSING 标记） | 以后决定是否排除，或者降低历史分位的可信度 |
| V-19 | P2 | OPEN | 没有任何可用数据时，PIT 状态会显示 COMPLETE（因为没有任何不完整的证据） | 以后增加 EMPTY 或 NOT_ASSESSED 状态 |

## T. Phase 7 问题（来源：`docs/audits/phase-7/issue-register.md`）
本阶段没有 P0。V-15、V-16 等待第二轮独立复审（没有标为已通过）；V、E、I、C、D 系列的其他问题状态都没有改变。

| ID | 级别 | 状态 | 问题 | 证据 / 后续 |
|---|---|---|---|---|
| T-01 | P1 | **ACCEPTED（ChatGPT 第一轮复审已接受）** | **规范变更：** CLAUDE.md 第 0 节新增 Phase 7 回测纯计算例外条款 | `evidence/claude-md-diff.txt` |
| T-02 | P1 | FIXED | 自测中发现：信号查询每次都扫描该信号的全部数据点，长期回测时耗时随数据量平方增长，并且 future_rejected 计数被重复累加 | 改为按观测日期排序加二分查找，只扫描到最新可用的观测为止。结果不变（探测运行的数值一致），耗时从 0.08 秒降到 0.03 秒 |
| T-03 | P2 | FIXED（设计调整） | 等权目标仓位没有给交易成本留余量，导致多次买入因现金不足而被减量 | 预留 0.5% 现金（CASH_BUFFER，UNVALIDATED）。剩余的减量是隔夜跳空造成的，属于真实情况，仍然会被计数 |
| T-04 | P2 | BLOCKED | 没有真实历史数据（价格、退市、成分历史、基本面、基准），全部使用合成数据；真实样本中幸存者偏差的覆盖情况无法验证 | 需要数据源授权、正式库，以及 0004/0005 和灾难恢复的前置条件 |
| T-05 | P2 | BLOCKED（依赖） | Phase 6 估值信号只能以 UNVERIFIED 状态接入，默认 DISABLED | 等 Phase 6 第二轮独立复审 |
| T-06 | P2 | OPEN | E-19 未解决：还没有宏观数据（FRED 版本）的适配器；宏观信号必须自带 known_at 才能使用 | 先补齐 E-19 |
| T-07 | P2 | OPEN | 引擎的简化：只做多，等权，只有日线；不能做空，没有日内数据；未成交部分不顺延；买入按整数股；不考虑分红税；现金不计利息（无风险利率只用于 Sharpe） | 以后扩展，扩展时发布新的引擎版本 |
| T-08 | P2 | OPEN | 显著性检验用正态近似，没有做自相关调整（例如 Newey-West）；Bonferroni 调整偏保守；没有实现 Deflated Sharpe 和 PBO | 以后改进 |
| T-09 | P2 | OPEN | Walk-forward 只按单一目标指标选参数，没有嵌套交叉验证；保留段使用被选中次数最多的参数 | 以后改进 |
| T-10 | P2 | OPEN | 冲击成本采用平方根模型，系数 UNVALIDATED；价差使用固定 bps（没有报价数据） | 以后用真实成交和报价数据校准 |
| T-11 | P2 | OPEN | 市场环境只根据基准判断，阈值是固定值 | 以后可以接入 Phase 5 的 Regime（以信号形式） |
| T-12 | P2 | OPEN | 回测记录没有持久化 | 需要数据库，依赖 0004/0005 前置条件 |
| T-13 | P2 | OPEN | 代码版本标识由调用方提供，本包不执行 Git 命令，也不读取文件；默认值是包版本号 | 以后由服务层提供源码哈希 |
| T-14 | P2 | OPEN | 只在持仓全部卖出时，才把持有期间的分红计入那一笔交易的盈亏；部分卖出的交易不包含分红 | 以后按股数分摊 |
| T-15 | P2 | OPEN | 非破产退市且没有退市价时，按最后收盘价处理，可能偏乐观（已有标记）；破产且没有价格时按 0 处理 | 需要真实的退市收益数据 |
| T-16 | P2 | OPEN | `future_rejected` 统计的是"存在但尚未可见"的数据点个数，数值可能很大，只能用于审计参考 | 以后改为按信号名统计 |

### T（续）：Phase 7 第一轮复审 P1 整改与 Phase 5/6/7 联调（2026-11-27，来源：`docs/audits/phase-7-review-remediation/issue-register.md`）
Phase 6、Phase 7 都等待 ChatGPT 第二轮独立复审，**都不是 PASS**；Phase 8 没有开始。

| ID | 级别 | 状态 | 问题 | 证据 / 后续 |
|---|---|---|---|---|
| P1-A | P1 | FIXED（等待第二轮复审） | 公司行为 PIT：known_at 未使用、naive 不拒绝、`until()` 只按 ex_date | `evidence/p1-a-remediation.txt` |
| P1-B | P1 | FIXED（等待第二轮复审） | 基准 PIT：缺 known_at 照常使用、naive 不拒绝、修订覆盖、`until()` 不按 known_at、time_halves 丢配置 | `evidence/p1-b-remediation.txt` |
| P1-C | P1 | FIXED（等待第二轮复审） | 拆股未调整未成交订单 | `evidence/p1-c-remediation.txt` |
| P1-D | P1 | FIXED（等待第二轮复审） | Walk-forward 配置未校验，显式 0 被当成默认步长 | `evidence/p1-d-remediation.txt` |
| T-17 | P1 | FIXED | 重新买入时按过期的 last_close 计算股数 | 同上 p1-c |
| T-18 | P1 | FIXED | Phase 6 禁用边界的三条绕过路径（改 source、trust 字符串、真值字符串开关） | `evidence/integration-contract-matrix.md` |
| T-19 | P1 | FIXED | 复现记录没有明确写出 Phase 6 默认 DISABLED 和复审状态 | 同上 |
| T-20 | P2 | OPEN | Phase 6 适配器不检查报告 status（附属分数以 UNVERIFIED 进入） | 联调测试固定当前行为 |
| T-21 | P2 | OPEN | 策略未引用的风险预警信号不出现在回测结果和记录中 | 同上 |
| T-22 | P2 | OPEN | 同一 (标的, ex_date, 类型) 的多条公司行为视为版本，同日同类两笔分红需合并 | 设计说明 |
| T-23 | P2 | OPEN | 持仓标的的公司行为在 ex_date 开盘时未知则不应用，价格跳变（有警告） | 设计说明 |
| T-24 | P2 | OPEN | engine-v1.1 行为变化（未标时间的基准默认不可用），版本号已升 | 复现记录区分版本 |
| X-01 | P2 | OPEN | Phase 5 `detect()` 忽略 Phase 6 估值置信度和过期标记 | 需单独授权修改 Phase 5 |
| X-02 | P2 | OPEN | 绕过 Phase 6 直接传 NaN P/E 给 Phase 5 时不提示 | 需单独授权修改 Phase 5 |
| X-04 | P2 | OPEN | 生产代码没有 Phase 5 → Phase 7 适配器；完整性 / 置信度无法进入 Phase 7 | 需要设计决定 |

### V（续）：Phase 6 第二轮复审材料中的新发现（2026-11-27，来源：`docs/audits/phase-6-second-review-package/NEXT_STEP.md`；Phase 6 源码没有修改）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| V-20 | P2（建议） | OPEN | PitView 可直接构造或修改，绕过 `point_in_time()` / `_proof()` | 等复审决定 |
| V-21 | a/b/c **P1**；d/e/f P2 | a/b/c（以及 d：同行溢价）**FIXED — PENDING INDEPENDENT REVIEW**（2026-11-27，`phase-6-v21-v22-dcf-remediation/`）；e/f OPEN | 接近浮点极限的有限输入溢出：OK 状态的情景 / 同行结果为 inf；**OK 报告中 `margin.upside_to_base = inf`** | 修复需要单独授权修改 Phase 6 |
| V-22 | **P1** | **FIXED — PENDING INDEPENDENT REVIEW**（2026-11-27） | `fundamentals_quality` 无有限性检查：**OK 报告中业务质量分为 NaN** 并进入 `backtest_record`（Phase 7 适配器会丢弃该字段） | 同上 |
| V-23 至 V-25 | P2（建议） | OPEN | 同行 / 反证证据缺时间字段；observation_date 按 as_of 时区的日期比较；`datum_from_pit` 默认 observation_date 为 None | 等复审决定 |

### V（续）：V-21 / V-22 整改与独立 DCF 引擎（2026-11-27，来源：`docs/audits/phase-6-v21-v22-dcf-remediation/issue-register.md`）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| V-26 | P2 | OPEN | V-21a / V-22 的两处防御性检查（数值安全均值后的有限性检查、ramp 之后的结果检查）在当前输入下不可达，对应变异测试无法区分（等价变异） | 保留为防御层；已在变异测试证据中说明 |
| DCF-01 | P2 | OPEN | DCF 引擎的全部取值范围和驱动因素是 UNVALIDATED 先验；没有用真实公司数据验证 | 需要真实数据和单独授权 |
| DCF-02 | P2 | OPEN | 年末折现、每情景固定 WACC、线性收敛、不建模 NOL | 以后按需扩展（新版本号） |
| DCF-03 | P2 | OPEN | 没有 PIT 数据解析器，`Provenance` 只是预留接口；没有接入数据源 | 需要数据源授权 |
| DCF-04 | P2 | OPEN | DCF 引擎与现有 Phase 6 `dcf.py`（5 年、Gordon）并存，两者结果不互通 | 是否统一由用户决定 |

### V（续）：DCF P1-01 / P1-02 / P2-01 / P2-02 整改（2026-11-27，来源：`docs/audits/phase-6-dcf-p1-remediation/issue-register.md`）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| DCF P1-01 | P1 | **FIXED — PENDING INDEPENDENT REVIEW** | 每股价值的分子（估值日股权价值）与分母（第 10 年稀释股数）时点不一致 | 按时点分配（V_0），稀释率 [0, 0.5)，回购拒绝；`dcf-engine-v1.1` |
| DCF P1-02 | P1 | **FIXED — PENDING INDEPENDENT REVIEW** | 重复调整标签被字典覆盖，金额静默丢失 | 重复标签拒绝，逐项求和 |
| DCF P2-01 | P2 | **FIXED — PENDING INDEPENDENT REVIEW** | Phase 6 V-21b 中位数对次正规数下溢 | 溢出与下溢都安全的中点算法 |
| DCF P2-02 | P2 | **FIXED — PENDING INDEPENDENT REVIEW** | datetime 被当作 date 接受，之后比较抛出 TypeError | 只接受纯 date；UTC 日历日期政策 |
| DCF-05 | P2 | OPEN | `Provenance.lineage` 非可迭代时报告构建抛出 TypeError（超出本次授权，未修复） | 需要单独授权 |
| DCF-06 | P2 | OPEN | 第 10 年后不再稀释；不建模回购（模型局限） | 记录 |

## ES. ESROS 策略登记问题（2026-11-27，来源：`docs/project/esros-strategy-design.md`、`docs/audits/esros-registration-2026-11-27/`）
本节是**设计登记阶段**发现的风险和未解决问题，策略**没有实施，也没有授权实施**。本次登记没有改变其他任何问题的状态。

| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| ES-01 | P2 | OPEN | **决策时点冲突**：信号依赖 T 日收盘才知道的成交量和收盘位置，而"当日买入"发生在收盘前 | 设计已定义三种入场变体（E1 尾盘 15:45、E2 次日开盘、E3 确认后），分开回测；D1 最终确定时刻和全天成交量外推规则 |
| ES-02 | P2 | BLOCKED | 没有退市股票、历史成分和退市收益，股票部分有幸存者偏差（同 T-04） | 需要数据源授权；在此之前的任何结果都必须标注幸存者偏差 |
| ES-03 | P2 | BLOCKED | 没有历史日内 K 线（5/15/60 分钟），E1 入场、尾盘收复和多周期确认无法回测 | 需要 Phase 3C 真实接口授权或付费数据源 |
| ES-04 | P2 | BLOCKED | 没有逐笔成交和买卖方向数据，大单、主动卖出、资金承接无法计算（关联 E-08、L-14） | v1 记为 MISSING，不参与评分 |
| **ES-05** | P2 | **BLOCKED（关键路径）** | **完全没有历史期权链**（bid/ask、IV、Greeks、OI、成交量、快照时间），期权部分（H2、OERS、期权回测）无法检验（关联 E-08、L-14） | 用户选定并授权期权数据源；只能用真实报价回测，不得用股票涨跌幅推算 |
| ES-06 | P2 | BLOCKED | 没有"当时已知"的历史财报日期和业绩指引，财报风险规则和类别 C 排除不完整 | 需要带 known_at 的事件数据源 |
| ES-07 | P2 | BLOCKED | SEC 8-K 等公司事件只有适配器，SEC 为 disabled，没有真实数据（关联 I-14） | 依赖 P2 正式验收和 SEC live 授权 |
| ES-08 | P2 | BLOCKED | 新闻、监管调查、诉讼数据不可用（同 E-05） | 依赖新闻源授权 |
| ES-09 | P2 | OPEN | 没有时点行业分类，行业性抛售识别和同行业相关性风险无法严格实现 | D1 选定行业分类来源 |
| ES-10 | P2 | OPEN（依赖） | 宏观数据时点语义未解决（E-19），信用利差等宏观观察不能用于真实历史回放结论 | 先解决 E-19；在此之前只用行情类观察 |
| ES-11 | P2 | OPEN | 拆股、特别分红后的 OCC 合约调整没有数据和处理规则 | D4 识别调整合约并单独处理或排除 |
| ES-12 | P2 | BLOCKED | 期权链和日内数据的时点持久化需要新的迁移，依赖 0004/0005、灾难恢复和离线私钥验证等正式库前置条件 | 按路线图第 6 节；或经批准的只读替代方案 |
| ES-13 | P1（开工前） | OPEN | CLAUDE.md 第 0 节没有 ESROS 例外条款，按"禁止提前开发"目前不能写任何策略代码 | D1 提出修改提案，批准后才能开始 D2 |
| ES-14 | P2 | OPEN | Phase 7 回测引擎只支持股票、多头、日线（T-07），不支持期权持仓、到期和行权 | 以新引擎版本或独立模块扩展，不修改已交付引擎 |
| ES-15 | P2 | OPEN | `pqp.strategies.esros` 是否允许直接导入 `pqp.intelligence`（regime、mtf）还是只接收其输出 | D1 决定，并用架构测试固定 |
| ES-16 | RISK | OPEN | 极端事件稀少且在时间上高度聚集（例如 2020 年 3 月），按日期聚类后的有效样本可能只有几百个，复杂模型容易过拟合 | D2 先量化有效样本量；置信区间按日期聚类；优先简单模型 |
| ES-17 | P2 | OPEN | IV 条件模型（急跌反弹后的 IV 回落）和成交价校准都需要真实期权数据估计 | 依赖 ES-05；校准前一律按 ask 买入、bid 卖出 |
| ES-18 | P2 | OPEN | 多重检验和过拟合控制：参数、入场变体、退出方案、合约分桶组合很多（关联 T-08、T-09） | D1 预注册；记录全部试验；Deflated Sharpe 和 PBO |
| ES-19 | P2 | OPEN | 期权定价、Greeks、IV 反解等通用部分与将来的期权模块（路线图 Phase 5 Options Intelligence 等）可能重叠 | D1 评估边界，避免重复建设 |
| ES-20 | P2 | OPEN | 用户提供的研究案例（MU 660 Call、NVDA 150 Call，2026-11-27 到期）没有核实，项目没有任何期权数据 | 有数据后按统一的时点规则复盘，不做特殊处理 |
| ES-21 | P2 | OPEN | 期权和日内数据源的费用、历史深度、是否包含已退市标的都没有评估 | D1 只做文档调研；采购和试用需要用户决定 |
| ES-22 | P2 | OPEN | ESROS 登记指令中写的"P2 R2、R3 和 P2 Integration 尚未完成"，与 `project-status.md` 第 2 节的记录（开发者已完成、有条件审查、正式验收 Pending）不一致 | 本次没有改动 P2 状态，按 project-status.md 记录；请用户确认哪一个准确 |

## P8. Phase 8 开发与 Phase 5/6/7/8 集中审查（2026-12-03，来源：`docs/audits/phase-6-7-8-development-and-final-review/issue-register.md`）
本轮确认的 P1 共 18 项，全部 CLOSED（有回归测试和变异测试），明细见来源文件。下面只列尚未关闭的问题。

| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| P8-01 | P1（规范） | OPEN | CLAUDE.md 第 0 节没有 Phase 8 例外条款，与已开发的 `src/pqp/portfolio/` 冲突；Claude 的修改被权限控制拒绝 | 用户本人决定；拟议文字见 `evidence/claude-md-proposed-phase8-exception.md` |
| R5-06 | P2 | CLOSED（2026-12-03，见 P9 节） | 价格冻结时入场安全分为 ACCEPTABLE / HIGH | 已授权并修复 |
| RR-08 | P2 | CLOSED（2026-12-03） | 新闻源不可用时 `stock_risk` 仍可为 OK / R0 | 加标记或 R1 下限 |
| RR-09 | P2 | CLOSED（2026-12-03） | `opportunity._liquidity` 没有跟随 R5-01 / R5-03 | 同样的日历和过期规则 |
| RR-07 | P2 | CLOSED（2026-12-03） | Phase 7 信号的同时已知冲突版本静默取较大值；不明确的公司行动计数标签错误 | 与 R7-04 统一 |
| RR-10 | P2 | CLOSED（2026-12-03） | Phase 7 公司行动未应用时仍返回 OK（只有警告） | 建议返回 PARTIAL；Phase 8 已按不可用处理 |
| R8-12 | P2 | CLOSED（2026-12-03） | 最小方差在极端条件数时不收敛（如实报告 NOT_CONVERGED） | FISTA / 排序投影 |
| RR-06 | P2 | CLOSED（2026-12-03） | Phase 8 无日历，盘中价格点可能被当作收盘价 | 设计决定 |
| TL-01 | P2 | OPEN（原有） | `mypy tests` 在未修改的旧测试中有 230 个错误 | 单独清理 |

Phase 5 已正式 PASS（2026-11-21），但本轮发现并整改了 4 项 P1（R5-01 至 R5-04），需要重新独立复审。

## P9. Phase 5–8 针对性整改 + Phase 9 启动检查（2026-12-03，来源：`docs/audits/phase-9-research-dashboard/issue-register.md`）
本轮关闭：R5-06、RR-07、RR-08、RR-09、RR-10（有回归测试和变异测试）。RR-06、R8-12：修复完成，补丁未应用（PATCH-READY）。

| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| P9-01 | P1（规范） | OPEN（已获用户对话授权，代码已实现） | CLAUDE.md 没有 Phase 9 例外条款，与已实现的 Phase 9 代码冲突 | 用户本人修改 CLAUDE.md |
| P9-02 | P1 | RESOLVED（2026-12-03） | FastAPI / Starlette / uvicorn 缺失 | 用户批准后已安装 |
| P9-03 | P1 | RESOLVED（2026-12-03） | argon2-cffi 缺失 | 已安装 |
| P9-04 | P1 | RESOLVED（2026-12-03） | 前端工具链缺失 | 用户授权后在 `web/` 中安装 |
| P9-05 | P2 | BLOCKED | 认证 / 任务持久化需要迁移（0004 / 0005 冻结） | Repository 接口先行 |
| P9-06 | P2 | OPEN | Phase 5–8 状态取值不统一，服务层需要集中映射 | WP9-0 |
| RR-06、R8-12 | P2 | CLOSED（2026-12-03，补丁已应用） | 见 `docs/audits/phase-9-research-dashboard/evidence/phase8-proposed-patch/` | — |

### P9（续）：Phase 9 实现与独立审查（2026-12-03 晚，来源：`docs/audits/phase-9-research-dashboard/issue-register.md`）
审查发现 P9R-P1-1 至 P1-4、P2-1 至 P2-13、P2-15 已全部修复（有回归测试）。仍未关闭：

| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| P9R-P2-14 | P2 | OPEN | 报告、任务和回测运行记录没有所有者和保留期限 | 持久化时处理 |
| P9-07 | P2 | OPEN | 前端没有横屏 / 全屏图表模式；没有在真实浏览器中检查 | 下一轮 |
| P9-05 | P2 | BLOCKED | 认证 / 任务的持久化需要迁移 | 迁移另行授权 |

## P10. Phase 5–9 复审准备 + Phase 10-L（2026-12-04，来源：`docs/audits/phase-5-9-independent-review-preparation/unresolved-issues.md`、`docs/audits/phase-10-local-deployment/unresolved-issues.md`）
已关闭：P9R-14（所有者 / 隔离 / 保留，WP10-3）；P9-05 在隔离的应用数据库上解决（正式库仍冻结）；Phase 10 独立审查 P0-1（URL 守卫绕过）、P1-1（滞留任务）、P1-2（保留策略未执行）、P1-3（日志打码遗漏）、P1-4（PID 复用误杀）及多项 P2（均有回归测试）。

| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| P10-01 | P1（环境） | BLOCKED | Docker 构建 / Compose 启动：Colima VM 镜像下载超时 | 用户换网络 / 提供镜像 / Docker Desktop |
| P10-02 | P2 | BLOCKED | Python 依赖漏洞扫描没有工具 | 批准 pip-audit |
| P10-03 | P2 | OPEN（2026-12-12：桌面 Chrome 无头 + CDP 验收 28/28，见 `phase-5-10L-final-review-and-3d/browser-acceptance.md`；手机 Chrome 仍未做） | 真实浏览器的交互式验收（含手机 Chrome）未进行 | 用户按手动步骤检查手机 Chrome |
| P10-04 至 P10-09 | P2 | OPEN | 限流状态不持久；令牌表不清理；清理后的悬空引用；WebSocket 主题权限；Intel / Linux 未实测；极端条件数不收敛 | 见来源文件 |
| R6-SBC | P1 | FIXED 2026-12-12 — PENDING REVIEW（重复计算的输入现在被标记 `SBC_DOUBLE_COUNT_UNVERIFIED`；数值不变） | SBC 与稀释重复扣减 | `phase-5-10L-final-review-and-3d/phase5-10L-review-map.md`；剩余 P6-SBC-2（机器可验证需契约变更） |
| P10-C | — | DEFERRED | 云端部署 | 未授权 |
| P1-ACC-01 | P1（验证工具） | OPEN（2026-12-12） | 50 项本地验收脚本未随 FIX-01 / 02 更新（PID 格式、期望库名）→ 验收中断 | `parallel-phase-3d-r1-3dp-10lr/local-acceptance-results.md`；10-L-R1 修复 |
| P8-MUT-01 | P2 | OPEN（2026-12-12） | `lipschitz_bound` max 代替 min 的变异体存活（只影响收敛速度） | `parallel-phase-3d-r1-3dp-10lr/phase5-8-supplemental-review.md` |
| AUTH-MD | — | BLOCKED（2026-12-12） | CLAUDE.md 缺 Phase 8 / 9 / 10-L / 3D / 3D-P / 3E 条款，阻塞本轮开发 | `parallel-phase-3d-r1-3dp-10lr/evidence/claude-md-clauses-needed.md` |
| P10-05 / P10-06 | P2 | FIXED 2026-12-12 — PENDING REVIEW | 令牌 / 会话族清理；清理后的悬空引用 | `phase-5-10L-final-review-and-3d/phase10L-fixes.md`（FIX-05 / FIX-04） |
| P10-12 | P2 | OPEN（2026-12-12 新） | API 运行中时 `pqp-start.sh` 不拉起已停止的应用库 | 运维改进 |
| 3C-R1 | P1 | FIXED 2026-12-12 — PENDING REVIEW | crosscheck：delayed vs frozen、UNKNOWN vs UNKNOWN、缺失币种、时间基准不同时仍比较 | `phase-5-10L-final-review-and-3d/phase3c-final-review.md` |
| 3C-R2 / R3 | P2 | FIXED 2026-12-12 — PENDING REVIEW | RockFlow 参数未校验；JSON-RPC 响应 id 未核对 | 同上 |
| 3C-R4 / R5 / R6 | P2 / — | OPEN / BLOCKED | 客户端白名单不是安全边界；真实接口只读验证未授权 | 同上 |
| P3D-01 | P2 | OPEN（2026-12-12 新） | 运行时未接入采集源（监控始终 INSUFFICIENT_DATA）；engine stream 事件未桥接健康簿；Watchdog 重启未接到 runner | `phase-5-10L-final-review-and-3d/phase3d-gap-matrix-and-delivery.md` |
| P3D-PERSIST | — | IMPLEMENTED / TESTED（2026-12-12，一次性集群；迁移 ingest_0001 仍是提案，待复审） | Phase 3D 持久化版 | `phase-3c-r2-3d-r1-3dp-3e-real-data/phase3dp-persistence-validation.md` |
| P6-SBC-2 | P2 | OPEN（2026-12-12 新） | SBC 口径无法机器验证 | 估值输入契约增加 SBC 金额 / 稀释来源（需复审决定） |
## R2. Phase 3C-R2 / 3D-R1 / 3D-P / 3E 问题（2026-12-12，来源：`docs/audits/phase-3c-r2-3d-r1-3dp-3e-real-data/unresolved-issues.md`）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| SPEC-3E-01 | P1 | OPEN | CLAUDE.md 没有 3D-R1 / 3D-P / 3E 真实接入条款（依据对话指示开发） | 用户加入条款 |
| CRED-01 | P1 | BLOCKED | Longbridge / FMP / Alpha Vantage / FRED / SEC 凭证为空 | 用户填写凭证 |
| NET-IBKR-01 | P1 | BLOCKED | 没有 IB Gateway | 用户启动只读 Gateway |
| DATA-STALE-01 | P1 | BLOCKED | 正式库 Yahoo 历史停在 2026-11-06 | 正式库写入授权 |
| P10-12 | P1 | IMPLEMENTED / TESTED（2026-12-12，待复审） | 启动顺序 / 锁 / 状态 | `test_start_reliability.py` 10 项；验收 53/53 |
| P1-ACC-01 | P1 | IMPLEMENTED / TESTED（2026-12-12，待复审） | 验收脚本 PID 格式 | 同上 |
| DATA-INTRADAY-01 | P1 | BLOCKED（时间敏感） | 正式库日内缺口 3,175 个窗口；1m 已不可从 Yahoo 补回，5m / 15m 约在 2027-01-04 前可补 | 正式库写入授权 |
| NEWS-UNOFFICIAL-01 | P2 | OPEN | 唯一可用新闻源为非官方 Yahoo | 有 key 后切换 |
| QUOTE-FEED-01 | P2 | OPEN | Yahoo 快照无事件时间 / feed 类型 | 有券商凭证后改用推送 |
| PIPE-PERSIST-01 | P2 | OPEN | 持久化模式未在本机应用库演练 | 用户显式 `ingestdb init` 后演练 |
| PIPE-CURATED-01 | P2 | OPEN | 实时多源选优未实现 | 第二个实时源到位后 |
| WIRE-01 | P2 | IMPLEMENTED / TESTED（2026-12-12 第二轮，待复审） | FMP / SEC / FRED 接入 hub 与页面；Longbridge 第二报价源 | 凭证到位后真实验证 |
| WIRE-IBKR-01 | P2 | IMPLEMENTED / TESTED（2026-12-13，待复审） | IBKR 接入运行时（检测 + 晚加入） | 真实连接待 Gateway |
| NEWS-FAILOVER-01 | P2 | OPEN | 新闻切换仅替身验证（FAILOVER_NOT_VERIFIED） | 第二个新闻源凭证 |
| CIK-01 | P2 | OPEN | SEC 请求使用种子文件 CIK（UNVERIFIED） | 用 SEC company_tickers 核对 |
| NEWS-CLASS-01 | P2 | OPEN | 新闻分类为关键词规则 | 后续改进 |
| MUT-3E-01 | P2 | 记录 | 2 个等价变异（冗余防线） | 独立审查复核 |

## R3. Phase 3C-R3 / 3E-R1 / IB Gateway（2026-12-13，来源：`docs/audits/phase-3c-r3-3e-r1/unresolved-issues.md`）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| IBG-01 | P1 | BLOCKED | IB Gateway 未安装（官方版本已核实） | 你批准下载 / 安装 / Paper 登录 |
| LOCAL-01 | P1 | BLOCKED | 本机正式部署从未启动 | 你批准 local-ingestion-readiness 步骤 A–G |
| P9-GAP-01 | P1 | OPEN | Phase 5–8 研究页面只连空仓储 | R9-1 研究数据适配层（需正式库只读方案） |
| DATA-INTRADAY-01 | P1 | BLOCKED（时间敏感，更新） | 1h 最早约 2026-12-23、5m / 15m 约 2027-01-03 超出 Yahoo 深度 | 正式库写入授权 |
| IBKR-OPT-01 | P2 | OPEN | IBKR 期权链未实现 | Gateway 可用后 |
| CURATED-01 | P2 | OPEN | 实时选优只在单一真实来源上运行 | 第二个实时源 |
| PIT-01 | P2 | OPEN | FRED / SEC 时点数据未接入服务层 | R9-3 |
| STRESS-01 | 范围 | OPEN | 组合压力测试 / VaR 未实现 | 你决定 |

## OI. 全市场期权情绪引擎（2026-12-19，来源：`docs/audits/phase-options-intelligence/gaps-credentials-permissions.md`）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| OI-G1 | P1 | BLOCKED | ORATS 未订阅（无 Greeks / IV 历史 / 逐笔 / 历史回测） | 订阅 + ORATS_TOKEN |
| OI-G2 | P2 | BLOCKED | Longbridge 凭证 + OPRA 权限 | 填凭证、开通权限 |
| OI-G3 | P2 | BLOCKED | Cboe 路径不可读 + 许可 | 订阅后提供接口说明 |
| OI-G7 | P2 | OPEN | 注册表缺行业 ETF / 能源股 / 指数期权映射 | 批准注册表数据操作 |
| OI-G8 | P2 | OPEN | 个股 IV 历史仅内存累积 | options_0001 持久化（需批准） |
| OI-G9 | P2 | BLOCKED | 个股期权情绪无法历史回测 | 历史期权数据 |
| OI-G10 | P3 | OPEN | 股息率 q = 0 | 用 FMP lastDividend |
| OI-G11 | P1（规范） | OPEN | CLAUDE.md 无期权引擎例外条款 | 你修改 CLAUDE.md |


## R9. 本地 Web 研究终端 + 免费数据源（2026-12-19，`docs/audits/phase-r9-local-research-terminal/`）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| R9-I1 | P1（规范） | OPEN | CLAUDE.md 无 R9 例外条款 | 你决定（A-1） |
| R9-I2 | P1 | OPEN | SEC_USER_AGENT 为空 → 无 PIT 财报，DCF 无真实输入 | A-2 |
| R9-I3 | P2 | OPEN | 市场状态缺 VIX / 板块 ETF / 领涨股 → regime UNKNOWN | A-4 |
| R9-I4 | P2 | OPEN | 研究数据只在内存，重启后重新采集约 16 分钟 | A-5 / A-6 |
| R9-I5 | P2 | OPEN | 研究 K 线只有一个非官方延迟源（Yahoo） | A-7 第二数据源 |
| R9-I6 | P1（审查） | PENDING REVIEW | 因子准入规则修改：无公司行为的资产（指数）接受原始价格口径 | A-9 |
| R9-I7 | P2 | OPEN | 另一会话改写的 cboe.py 使 test_cboe_never_requests_and_states_why 失败（同步调用 async verify），并有 4 处 lint | 由该会话 / 你处理（K-1） |
| R9-I8 | P2 | OPEN | GDELT 全天 429；World Bank GDP 端点超时 / 503 | 重试后再验证 |


## R9 自审 / R10 / MI-5B（2026-12-20）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| R10-I1 | P0 | CLOSED 2026-12-19（你已移走密钥并清空 .env.example；env 模板测试 2/2） | .env.example 含真实密钥 | 建议更换对话中出现过的 FRED / FMP 密钥 |
| R10-I2 | P2 | OPEN | Massive 已真实验证，但尚未接入 hub 采集任务作为自动备用源 | 下一阶段 |
| R10-I3 | P2 | PENDING_USER_AUTHORIZATION | Regime 种子提案（VIX + 8 个板块 ETF） | 你批准后合入 seed |
| R10-I4 | P3 | OPEN | 刷新失败后登录页不尝试静默续期 | 前端小改进 |
| MI5B-I1 | P1（审查） | PENDING REVIEW | 无历史期权 / 新闻数据，案例只能部分回放；阈值未验证 | 需要付费数据源或更多案例 |
| MI5B-I2 | P2 | OPEN | Yahoo 盘前历史成交量为 0，盘前量能异常无法计算 | 需要其他日内数据源 |

## CTA-1 趋势跟踪（2026-12-22）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| CTA1-I1 | P1（规范） | OPEN — 需要用户决定 | 回测和信号用按需读取的 Yahoo 日线，没有走 CLAUDE.md 5.1 规定的 `load_bars`（正式库经准入的 K 线）；所有结果标为"真实数据模拟"，不是正式回测 | 正式库有这 21 只股票的准入日线后改用 `load_bars`，或由用户批准例外 |
| CTA1-I2 | P2 | OPEN | 观察池在 `config/cta_universe.yaml`，没有接到数据库里的监控列表 | 和 watchlist 服务合并 |
| CTA1-I3 | P2 | OPEN | 回测有幸存者偏差（只有今天仍在交易的股票），没有退市股数据 | 需要含退市股的数据源 |
| CTA1-I4 | P2 | OPEN | 回测是纯 Python、受 GIL 限制：8 只股票 2008 年至今（含走步和敏感性）约 4 分钟，期间同一进程其他请求变慢 | 改为进程池或预先计算 |
| CTA1-I5 | P3 | OPEN | 日内历史短（1h 约 730 天、15m 约 60 天），多周期只影响当前信号，回测只用日线；4h 需要至少 52 根 | 需要更长的日内数据源 |
| CTA1-I6 | P3 | OPEN | 页面切换中英文后回到第一个板块；研究信号按平台规则总是显示"部分数据 / 未复核" | 前端小改进 |
| CTA1-I7 | P3 | OPEN | 全部阈值、权重未校准（UNCALIBRATED_RULES）；单族策略之间相关性高，综合信号相对单族的提升有限 | 用正式数据做校准研究 |
| CTA1-F1 | P1 | FIXED 2026-12-22（`test_walk_forward_windows_never_overlap_train_and_test`） | 走步检验训练期最后一天和测试期第一天是同一天 | — |
| CTA1-F2 | P1 | FIXED 2026-12-22（`test_runner_cache_never_mixes_strategy_modes`） | 回测缓存把综合信号复用到单族策略，"策略对比"五列完全一样 | — |

## P11. 组合风险、优化与策略协同（2026-12-23，`docs/project/phase11-reports/13-open-items-and-limitations.md`）
| ID | 级别 | 状态 | 问题 | 后续 |
|---|---|---|---|---|
| P11-I1 | P1（规范） | OPEN — 需要用户决定 | 组合风险的价格来自 Yahoo（`cta_live.daily`），不是 `load_bars`（同 CTA1-I1） | 正式库有数据后改用 `load_bars`，或由用户批准例外 |
| P11-I2 | P2 | OPEN | 期权持仓行情只覆盖 OTM 扫描的合约 | 接入完整期权链 |
| P11-I3 | P2 | OPEN（按设计） | ACTUAL 持仓由用户手工输入，不读券商账户 | 导入需另行授权 |
| P11-I4 | P3 | OPEN | 最小方差优化 40 个资产约 5 秒（纯 Python） | 是否引入 numpy，用户决定 |
| P11-I5 | P2 | MITIGATED 2026-12-23（`test_past_the_request_budget_the_answer_is_collecting_not_a_timeout`、`test_a_blocking_options_source_does_not_hold_the_overview`、前端 `retries by itself after a cold-start TIMEOUT`） | 冷启动时 Yahoo 提供器在事件循环里同步解析 K 线，首个请求可超过 10 秒（504）；已加专用计算线程池、6 秒请求时限、页面自动重试 | 根本修复在 `pqp.market_data.providers.yahoo`（解析移到线程），需单独批准 |
| P11-I6 | P2 | DECIDED 2026-12-23（用户批准："只做多组合做空按 0% 处理"；`test_long_only_book_never_gets_a_short_suggestion`） | CTA 长短模式会给出负目标权重；只做多组合按 0% 处理并说明 | — |
| P11-I7 | P3 | PARTLY DECIDED 2026-12-23（用户："风险限额就是本金的4%-5%"，确认指整个组合最多亏 5%）：`max_drawdown` 0.20 → 0.05，新增提醒线 `drawdown_warning` 0.04（`budget-user-v2`，`test_drawdown_warning_line_and_limit`） | 其余限额（风险贡献、行业、主题、波动、Beta、VaR）、冲突比例、Regime 映射、VIX→IV 系数仍未校准 | 其余限额由用户按需设置 |
| P11-I8 | P3 | OPEN | 分类文件只覆盖示例代码，新代码归入 UNCLASSIFIED | 用户维护或接数据源 |
| P11-I9 | P3 | OPEN | 期权情绪需要数据中心运行，本机未运行时期权动量多为 UNKNOWN | 运行数据中心 |
| P11-I10 | P3 | OPEN | Phase 5 多周期只读正式库、运行时无数据，本阶段用 CTA 多周期代替 | 正式库有数据后统一 |
| P11-F1 | P1 | FIXED 2026-12-23（`test_long_only_book_never_gets_a_short_suggestion`） | 浏览器实测：只做多组合里 NVDA 被建议 −1.27%（做空） | — |
| P11-F2 | P2 | FIXED 2026-12-23（`test_align_lists_a_symbol_once_even_when_requested_twice`） | SPY 同时是持仓和基准时在相关矩阵中出现两次 | — |
| P11-F3 | P2 | FIXED 2026-12-23（`test_collecting_then_report_and_unpriced_model_weight`） | 模型组合用编造的成本价，未实现盈亏显示 0 | — |

- 新阶段的问题追加到本表（可以按阶段分节），编号不复用。
- 状态变化时，在"状态"一列注明日期和证据。
- 关闭一个问题必须有测试或审计证据，不能只写结论。
