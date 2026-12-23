# PersonalQuantPlatform 项目状态

- **截至：** 2026-12-19（最后更新：Phase R9 本地 Web 研究终端 + 免费数据源扩展（`docs/audits/phase-r9-local-research-terminal/`）：研究服务首次读取真实数据（Yahoo 1d/1h/15m、拆股、FRED 利率）；技术指标 15m/1h/4h/1d/1w；8 个新 Provider（Treasury / CFTC / ECB / BLS / World Bank FP.CPI REAL_DATA_VERIFIED；GDELT 429；Tiingo / Massive / BEA / SEC 凭证阻塞）；首次本地运行与真实浏览器登录在隔离 PQP_HOME 中验证；正式库只读、未修改；CLAUDE.md 仍为 e6d28685；没有任何阶段 PASS；项目 PENDING FINAL ACCEPTANCE。时间敏感：正式库 1h 缺口约 2026-12-23 起不可恢复）
- 规划见 [project-roadmap.md](project-roadmap.md)，问题见 [issue-register.md](issue-register.md)。
- 每个阶段的详细证据都在 `docs/audits/<历史编号>/`（README、execution-log、test-results、NEXT_STEP、sha256-manifest）。
- **本文件只记录有证据的状态。** "已验收"表示用户或 ChatGPT 给出了验收结论；"等待"表示还没有给出。

## 1. Phase 状态总表
| 路线图 Phase | 历史编号 | 状态 | 证据 |
|---|---|---|---|
| Phase 1 Infrastructure Foundation | 历史 Phase 1 | 完成 | CLAUDE.md 第 0 节；`dev-reprioritization-2026-11-14` |
| Phase 2 Core Architecture | 历史 Phase 2（迁移 0001–0003） | 完成 | 提交 `af9cd57`；正式库和测试库都在 alembic 0003 |
| Phase 3A Provider Architecture | 3A | 完成 | CLAUDE.md 第 0 节 |
| Phase 3B Historical Market Data & Data Quality | 3B、3B-R、R1、R1.1、R1.2、R1.2.1、F1 | 已审核或已验收 | `docs/audits/phase3b-r*`、`phase3b-f1` |
| 〃 | F2-1 | 已验收（0004 仍是提案，冻结） | `phase3b-f2-1`、`project-review-2026-11-16` |
| 〃 | F2-2a v2、task-0004-readme-revoke、F2-2b-1（方案 B） | 已验收 | 对应审计目录 |
| 〃 | F2-2b-2 v3 | 最终验收审计**建议 PASS**，但**记录中没有用户的书面确认**；正式备份 NOT EXECUTED | `phase3b-f2-2b-2-final-acceptance` |
| 〃 | F2-2b-3 | 有条件验收（只包括代码阶段），没有做过真实恢复 | `phase3b-f2-2b-3` |
| 〃 | F2-2b-4 灾难恢复 | **DEFERRED**（4-3 离线私钥验证为 BLOCKED）；不能视为 PASS 或 COMPLETE | `phase3b-f2-2b-4`、`phase3b-f2-2b-4-3`、`dev-reprioritization-2026-11-14` |
| Phase 3C Longbridge + IBKR + RockFlow Broker Integration | 3C | 开发完成；**代码阶段已有条件通过 ChatGPT 审查**（模拟数据阶段）；正式验收等待中。真实接口都**没有授权，也没有连接** | `docs/audits/phase-3c/` |
| Phase 3D Continuous Data Ingestion & Monitoring | 3D | 开发完成；开发者自测报告通过（1289 PASS / 0 FAIL / 0 SKIP）；**代码阶段已有条件通过 ChatGPT 审查**（依据 Phase 5 指令中的记录）；正式验收等待中。只用伪造数据源和伪造实时流；**没有持久化**（D-05） | `docs/audits/phase-3d/` |
| R9 自审 + R10 本地生产准备 | 本轮（2026-12-20） | **IMPLEMENTED / TESTED — PENDING INDEPENDENT REVIEW**；R9 自审修复 F-1..F-5（日内拆股检查失效、未收盘 K 线进入回测、重复 K 线崩溃、公司行为时间口径、单基准 RS）；R10 本地 SQLite 行情库（真实重启恢复 28 个序列）、数据源切换（Yahoo↔Massive 真实交叉验证一致，Tiingo 原始价格拒绝拼接）、Regime 种子提案（未应用）、数据健康面板、一键启动 / 停止 / 看门狗；浏览器 35/35 | `docs/audits/phase-r9-audit-r10/` |
| Phase 11 组合风险、优化与策略协同 | 本轮（2026-12-23） | **IMPLEMENTED / TESTED — PENDING INDEPENDENT REVIEW**；`pqp.portfolio_risk`（估值、暴露、风险、压力、因子、预算、优化、期权、What-if、Regime 映射，15 个纯计算模块）+ `pqp.coordination`（CTA / 多周期 / 期权 / DCF 信号适配、一致性、冲突 A–E、风险调整仓位、策略 What-if）+ 9 个接口 + 两个页面（13 / 12 个板块）；情景 A–I 测试；不改数据库、不迁移、不下单、不改持仓；价格来自 Yahoo（P11-I1） | `docs/project/phase11-design.md`、`docs/project/phase11-reports/` |
| CTA-1 趋势跟踪引擎 | 本轮（2026-12-22） | **IMPLEMENTED / TESTED — PENDING REVIEW**；`pqp.strategies.cta` 15 个纯计算模块（动量、均线、唐奇安、波动调整趋势、市场状态、多周期、相关性降权合成、仓位、组合风险、回测、走步、敏感性）+ 服务 / 接口 / CTA 页面 12 个板块；观察池在 `config/cta_universe.yaml`；用 Yahoo 真实历史日线做模拟回测（**不是**经 `load_bars` 的正式库回测，有幸存者偏差）；不读写数据库、不下单 | `docs/project/cta1-design.md`、`docs/project/cta1-reports/` |
| MI-5B 新闻前异常检测 | 本轮（2026-12-20） | **IMPLEMENTED / TESTED — PENDING INDEPENDENT REVIEW**；纯计算引擎 + Kalshi 实时监控 + 页面；真实回放 NVIDIA 2026-11-23 案例：默认规则下**未在 Level ≥ 2 检出**，敏感性分析显示信号与噪声不可分 | `docs/audits/phase-mi5b-prenews-anomaly/` |
| Phase R9 本地 Web 研究终端 + 免费数据源扩展 | 本轮（2026-12-19） | **IMPLEMENTED / TESTED — PENDING INDEPENDENT REVIEW / PENDING FINAL ACCEPTANCE**；真实数据进入研究服务；首次本地运行与登录：见 first-local-run-report.md 的最终状态 | `docs/audits/phase-r9-local-research-terminal/` |
| 全市场期权情绪引擎 | 本轮（2026-12-19） | **IMPLEMENTED / TESTED — PENDING REVIEW**；Yahoo / FMP / FRED 真实验证；付费期权源阻塞 | `docs/audits/phase-options-intelligence/` |
| Phase 3C-R3 / 3E-R1 / IB Gateway | 本轮（2026-12-13） | **IMPLEMENTED / TESTED — PENDING INDEPENDENT REVIEW**；实时选优、IBKR 运行时接入；IB Gateway DOWNLOAD_VERIFIED + INSTALLATION_READY（未安装）；本机持久化与正式库补数只做了只读准备 | `docs/audits/phase-3c-r3-3e-r1/` |
| Phase 3C-R2 / 3D-R1 / 3D-P / 3E 真实数据与持续管道 | 本轮（2026-12-12） | **IMPLEMENTED / TESTED — PENDING INDEPENDENT REVIEW**（两轮）；Yahoo、Yahoo News、Kalshi LIVE_VERIFIED；其余 Provider BLOCKED（凭证 / 网关），FRED / SEC / FMP / Longbridge 已接入运行时；新闻切换 FAILOVER_NOT_VERIFIED；持久化只在一次性集群验证；正式库没有写入 | `docs/audits/phase-3c-r2-3d-r1-3dp-3e-real-data/` |
| **Phase 4 Fundamental & Macro Intelligence** | P2（R1、F-1、R2、R3、集成） | **见第 2 节。** 2026-11-21 已基于交付报告通过有条件审查，允许进入 Phase 3C；正式验收仍在等待中 | `p2-phase-delivery`、`p2-independent-review` |
| Phase 5 Quantitative Intelligence Engine（部分） | P1 Factor Library（含 v1.1 整改） | **已验收（PASS）2026-11-14**。只是纯计算库，参数 UNVALIDATED | `p1-factor-library-impl`、`project-review-2026-11-16` |
| 〃 | R-1 Scanner（含 R-1.1） | **已验收（PASS）2026-11-14**。只在合成数据和 pqp_test 上验证 | `r1-scanner` |
| 〃 | **Phase 5 量化智能引擎（`pqp.intelligence`）**：多周期形态、Market Regime 分析、机会识别、信号可信度、因子目录，以及市场和个股风险预警（补充要求） | **正式 PASS（2026-11-21）**：第一轮 ChatGPT 独立审查有条件通过（E-10 已接受）；3 项 P1 整改（E-16、E-17、E-18）在第二轮独立复审中通过。只做纯计算，参数 UNVALIDATED，信号标为 UNVERIFIED_SIGNAL；用真实历史数据回放是 BLOCKED（E-04，并依赖 E-19）；组合风险是 DEFERRED（E-06）。**2026-12-03 集中审查又发现 4 项 P1（R5-01 时点泄漏、R5-02 NaN 宏观数据、R5-03 过期数据、R5-04 缺失新闻源），已整改：FIXED — PENDING INDEPENDENT REVIEW；在复审之前，2026-11-21 的 PASS 应视为需要重新确认**。R5-06 OPEN（需修改 Factor Library） | `docs/audits/phase-5/`、`docs/audits/phase-5-review-remediation/`、`docs/audits/phase-6-7-8-development-and-final-review/` |
| 〃 | Order Flow、Institutional、Options、Corporate Intelligence 分析 | 没有开始（缺少数据源，E-08） | — |
| Phase 6 Valuation & Bubble Detection | Phase 6 | **第一轮独立复审：需要 P1 整改，暂不通过**（V-04 已接受，V-01 至 V-03 确认有效）。V-15、V-16 已整改，**等待 ChatGPT 第二轮独立复审**（材料：`phase-6-second-review-package/`）。复审材料中发现的 V-21a/b/c、V-22（极端有限输入溢出后 OK 结果中出现 inf / NaN）经用户授权于 2026-11-27 整改：**FIXED — PENDING INDEPENDENT REVIEW**。同日新增独立 DCF 估值引擎 `src/pqp/valuation/dcf_engine/`（10 年 FCFF、WACC、Gordon / 退出倍数终值、四情景、敏感性）：**IMPLEMENTED — PENDING INDEPENDENT REVIEW**，不接入 Phase 5 / 7 / 8；独立审查发现的 DCF P1-01（每股价值时点）、P1-02（重复调整标签）和 P2-01（中位数下溢）、P2-02（日期类型）已整改（`dcf-engine-v1.1`）：**FIXED — PENDING INDEPENDENT REVIEW**。**Phase 6 不是 PASS。** 估值信号对 Phase 7 仍是 UNVERIFIED、默认 DISABLED。纯计算，只用合成数据；真实历史 PIT 估值验证 BLOCKED（V-05）。**2026-12-03**：V-21e、V-21f（P1）和 DCF-05、R6-01 至 R6-09（P2）已整改：FIXED — PENDING INDEPENDENT REVIEW | `docs/audits/phase-6/`、`phase-6-review-remediation/`、`phase-6-second-review-package/`、`phase-6-v21-v22-dcf-remediation/`、`phase-6-dcf-p1-remediation/`、`docs/audits/phase-6-7-8-development-and-final-review/` |
| Phase 7 Backtesting & Strategy Validation | Phase 7 | **第一轮 ChatGPT 独立复审：4 项 P1，暂不通过；T-01（CLAUDE.md 例外条款）已被接受。** P1-A（公司行为 PIT）、P1-B（基准 PIT）、P1-C（拆股与未成交订单）、P1-D（Walk-forward 配置校验）**已整改（2026-11-27），等待第二轮独立复审**；整改和联调中另外发现并修复 T-17、T-18、T-19（P1），登记 T-20 至 T-24（P2）。引擎版本升为 engine-v1.1。**不是 PASS。** 纯计算的 `src/pqp/backtest/`，只用合成数据；Phase 6 估值信号 UNVERIFIED、默认 DISABLED；真实历史数据 BLOCKED（T-04）。**2026-12-03**：集中审查的 R7-01 至 R7-03（P1：当天退市的待成交订单、非交易日退市、字符串 fill）和 R7-04 至 R7-08（P2）已整改：FIXED — PENDING INDEPENDENT REVIEW；RR-07、RR-10 OPEN | `docs/audits/phase-7/`、`docs/audits/phase-7-review-remediation/`、`docs/audits/phase-6-7-8-development-and-final-review/` |
| Phase 8 Portfolio & Risk Management | Phase 8 | **IMPLEMENTED — PENDING INDEPENDENT REVIEW（2026-12-03）**。同日稍后：RR-06（未完成日线）和 R8-12（最小方差的安全步长 + FISTA + 收敛证书）已修复，并在用户授权后应用（`docs/audits/phase-9-research-dashboard/evidence/phase8-proposed-patch/`），按用户 2026-12-02 指令开发：纯计算的 `src/pqp/portfolio/`（组合快照、风险引擎、限额与组合风险等级 R0–R4（E-06）、组合优化建议、止损与仓位建议、Phase 5/6/7 适配器、R-7 / R-8 门槛评估和分批建议、报告）。**只给建议，不下单，不连接券商**；只用合成数据测试。集中审查和整改后复核的 9 项 P1 已修复；R8-12（部分）、RR-06 OPEN。**规范冲突 P8-01：CLAUDE.md 没有 Phase 8 例外条款（Claude 的修改被权限控制拒绝），需要用户决定。不是 PASS** | `docs/audits/phase-6-7-8-development-and-final-review/` |
| Phase 9 Research Dashboard & Application | Phase 9 | **IMPLEMENTED — PENDING INDEPENDENT REVIEW（2026-12-03）**，用户在对话中授权：服务层 `src/pqp/services/`、FastAPI REST + WebSocket `src/pqp/api/`、认证 `src/pqp/auth/`（argon2id / bcrypt、不透明 Token、轮换、限流）、React + TypeScript 前端 `web/`（登录页 + 7 个研究页面）、报告与本地任务。只做研究与展示，没有交易权限。运行时没有接入数据源（返回 INSUFFICIENT_DATA）；认证存储原为内存（非生产）；2026-12-04 起在 Phase 10-L 的长期运行模式中使用 PostgreSQL 持久化认证，报告 / 任务 / 回测记录有所有者隔离和保留策略（P9R-14 已处理）；开发模式仍是内存存储（非生产）。独立安全 / 架构审查：4 项 P1、13 项 P2 已修复。**CLAUDE.md 没有 Phase 9 条款（P9-01），不是 PASS**；复审材料：`docs/audits/phase-5-9-independent-review-preparation/` | `docs/audits/phase-9-research-dashboard/` |
| Phase 10 Deployment, Reliability & Final Acceptance | Phase 10 | **Phase 10-L：IMPLEMENTED / TESTED — PENDING INDEPENDENT REVIEW（2026-12-04）**：本地原生部署（独立的应用数据库集群，只有 Unix socket；一个 uvicorn 进程同源提供 API + 前端；`scripts/pqp-*.sh`）、PostgreSQL 持久化认证与记录（提案迁移 `app_0001`，独立 Alembic 分支，未应用到任何正式库）、健康 / 就绪 / 状态检查、结构化与打码日志、加密备份与恢复（只限本地应用数据库）、安全加固；本地验收 50 / 50；独立审查 1 项 P0（URL 守卫可被绕过）+ 4 项 P1 已修复。**Docker 构建 / 运行 BLOCKED**（Colima 已安装，VM 镜像下载超时）。**Phase 10-C 云端部署暂缓**。正式库备份、灾难恢复演练没有执行。不是 PASS | `docs/audits/phase-10-local-deployment/` |

## 2. Phase 4（P2）详细状态
| 项目 | 状态 |
|---|---|
| **Developer implementation** | **Completed** |
| **Developer tests** | **Reported passed** |
| **Independent review** | **Conditional**（基于交付报告的有条件审查，允许进入 Phase 3C；I-05、I-06、I-07、I-11 等问题保留） |
| **Formal acceptance** | **Pending** |

| 子项 | 内容 | 记录 |
|---|---|---|
| R1 | 时点数据核心完成，包括事实身份、冲突、`as_of` 和 `known_at` 双时间查询、公开时间事件；**F-1** 数值规范化（`fact-id-v2`） | `p2-r1-implementation`、`p2-r1-review-package`、`p2-r1-f1-fix` |
| R2 | 生产采集调用链完成：PitIngestionService、Registry 集成、共享限流、Retry-After、重试、原子单元、命令行 `mdata pit` | `p2-phase-delivery` |
| R3 | 0005 v2 迁移提案、原始事实与标准化事实设计、数据血缘（InputRef）、内存仓储完成 | `p2-phase-delivery`、`docs/migrations/0005/`（v1 保存在 `v1/`） |
| P2 Integration | 开发者报告完成：完整测试 **1144 PASS、0 FAIL、0 SKIP**；**7 项没有运行**（6 项 live、1 项 Git） | `p2-phase-delivery/test-results.md`，清单 `62765b02…` |

**集中审查的重点：**
- **I-05：** 数据指纹是否应包含原始写法；
- **I-07：** 内存 store 和 0005 的公开时间事件身份规则不同。

**限制：**
- 只在模拟 HTTP 和合成数据上验证过，SEC 和 FRED 的真实 API 是 NOT TESTED；
- SEC 和 FRED 在 providers.yaml 中仍然是 disabled；
- 数据只保存在内存中，持久化要等 0004 和 0005。

## 2a. Phase 3C 详细状态（2026-11-21；审查状态后来更新为：代码阶段有条件通过）
| 项目 | 状态 |
|---|---|
| Developer implementation | Completed |
| Developer tests | Reported passed（完整运行 1245 PASS / 0 FAIL / 0 SKIP，7 项没有运行；Phase 3C 新增 101 项） |
| Independent review | Conditional pass（代码阶段） |
| Formal acceptance | Pending |
| 真实 API | Longbridge、IBKR、RockFlow **都没有授权**，只用模拟数据测试；providers.yaml 中全部是 disabled |
| 关键限制 | RockFlow 没有服务端只读权限，只能在客户端隔离，真实接入需要独立进程和单独授权（C-03）；C-01 和 C-02 需要在启用前用真实接口核实 |

## 2b. Phase 3D 详细状态（2026-11-21；审查状态后来更新为：代码阶段有条件通过）
| 项目 | 状态 |
|---|---|
| Developer implementation | Completed（`pqp.market_data.realtime`：engine、queue、stream、metrics、scheduler、bus） |
| Developer tests | Reported passed（完整运行 1289 PASS，Phase 3D 新增 44 项；重复运行 35 遍 0 次失败） |
| Independent review | Conditional pass（代码阶段） |
| Formal acceptance | Pending |
| 持久化 | **没有实施**：0004 和 0005 冻结，灾难恢复和离线私钥验证没有完成，测试库演练的前置条件不满足 |
| 真实接口 | 没有授权，没有连接；本阶段没有任何网络连接尝试 |

## 2c. Phase 5 详细状态（2026-11-21）
| 项目 | 状态 |
|---|---|
| Developer implementation | Completed（`src/pqp/intelligence/`：types、mtf、regime、risk、news、impact、confidence、opportunity、replay、catalog） |
| Developer tests | Reported passed（交付时全量 1451 PASS，Phase 5 新增 162 项；整改 R1 后的数字见 `phase-5-review-remediation/test-results.md`） |
| Independent review | 第一轮有条件通过；第二轮复审通过（2026-11-21） |
| Formal acceptance | **PASS（2026-11-21）**。P2、BLOCKED、DEFERRED 问题和 I/C/D 系列历史问题继续保留 |
| 验证 | 只基于合成的典型化场景；用真实历史数据回放是 BLOCKED（E-04）；不对外宣称任何准确率 |
| 真实数据 | 新闻源 BLOCKED（E-05）；估值和期权数据 BLOCKED（E-08）；没有网络连接、凭证、券商或正式数据库操作 |
| 规范 | CLAUDE.md 第 0 节新增 Phase 5 有限例外条款（E-10，**已接受**；范围不扩大） |

## 3. 环境和数据状态
| 项 | 状态 |
|---|---|
| 正式库 `pqp` | alembic 0003（来自本会话早先的只读记录；`md.bars` 808,520 行）。2026-11-16 以后没有访问过 |
| 测试库 `pqp_test` | alembic 0003；只用于集成测试 |
| 迁移 0004 | **提案，冻结，没有执行**（`docs/migrations/0004/`） |
| 迁移 0005 | **v2 提案，没有执行**，`down_revision` 为 0004（`docs/migrations/0005/`） |
| 数据源 | 只有 yfinance 启用；sec_edgar、fred、longbridge、ibkr、fmp、alphavantage 都是 disabled。RockFlow 不在 `ref.data_sources` 中，没有进入配置（C-04） |
| 凭证 | 没有配置 SEC、FRED、Longbridge、FMP、Alpha Vantage 的凭证（只检查过变量名，从没读取过值） |
| Git | **冻结**（不执行任何 Git 命令）；最后一次提交是 `af9cd57`，Phase 3 及以后的代码都没有提交 |
| 灾难恢复 | **DEFERRED**；离线私钥验证为 BLOCKED；代码和正式库都只在这台 Mac 上（风险已登记） |
| 复权数据回算（171,116 行）、MRNA 复核 | 没有执行（受限任务） |

## 4. 下一项开发任务
**（2026-12-12 稍后）并行开发轮（3D-R1 + 10-L-R1 + 3D-P + 3E）只完成了不需要新例外的部分，工作已停止**（`docs/audits/parallel-phase-3d-r1-3dp-10lr/`）：CLAUDE.md 仍没有 Phase 8 / 9 / 10-L / 3D 条款，用户决定先做设计与验证；**没有修改任何源码**。完成：3D-P 与 3E 设计、Phase 6 SBC 契约方案、Phase 5–8 补充变异测试（71 / 76 杀死，2 个等价）、FCFF / WACC 独立重算（68 项一致）、全量回归、与最终目标的差距分析（项目 PENDING FINAL ACCEPTANCE）。新发现 P1-ACC-01：50 项本地验收脚本未随 FIX-01 / 02 更新（40 PASS / 1 FAIL / 中断）。需要用户：把条款加入 CLAUDE.md 后再开始 10-L-R1 / 3D-R1 / 3D-P 代码。

**（2026-12-12）Phase 5–10-L 独立复审整改 + Phase 3C 最终审查 + Phase 3D 非持久化开发 + 全量验收已完成，工作已停止，等待 ChatGPT 独立复审**（`docs/audits/phase-5-10L-final-review-and-3d/`）。P10-FIX-01 至 06 已修复（上一轮把 P10-10 / P10-11 认定为等价变异体是错的，已补测试）；Phase 6 SBC 独立核算发现"重复计算的输入不会被提示"，已增加标记（数值不变）；Phase 3C 的 crosscheck 可比性与 RockFlow 参数 / 响应校验已整改；Phase 3D 新增任务化采集编排、Provider 健康与 Watchdog、监控 API 与页面（全部在内存中，`IN_MEMORY_NOT_RECOVERABLE`，只用 Fake Provider）；真实浏览器验收 28 / 28。**没有任何阶段被宣布 PASS。** 需要用户：CLAUDE.md 条款（P8-01、P9-01、P10L-01、3D）；批准 `uvx pip-audit`；解除 Docker 阻塞；真实数据源与正式库操作仍需单独授权。没有启动 3D 持久化、Phase 10-C 或 Phase 11。

**（2026-12-04）Phase 5–9 复审准备 + Phase 10-L 本地部署已完成，工作已停止，等待 ChatGPT 独立复审**（`docs/audits/phase-5-9-independent-review-preparation/`、`docs/audits/phase-10-local-deployment/`）。需要用户：把 Phase 8 / 9 / 10 条款加入 CLAUDE.md；解除 Docker 阻塞（换网络 / Docker Desktop）；决定数据源接入；批准 Python 依赖漏洞扫描工具；正式库相关操作仍需单独授权。没有启动 Phase 10-C，没有云端部署。

**（2026-12-03 晚）Phase 9 已实现，工作已停止，等待 ChatGPT 独立复审**（`docs/audits/phase-9-research-dashboard/`）。需要用户：把 Phase 8 / 9 条款加入 CLAUDE.md；决定数据源接入；持久化认证迁移需要另行授权。没有启动 Phase 10。

**（2026-12-03 稍后）Phase 5–8 针对性整改 + Phase 9 启动检查已完成，工作已停止**（`docs/audits/phase-9-research-dashboard/`）。CLAUDE.md 没有 Phase 8 / 9 例外条款（SHA-256 没有变化），按指令规定 Phase 9 只做了只读检查和开发规划，没有代码；还缺 FastAPI、argon2 和前端依赖。全量回归 2263 passed。等待用户修改 CLAUDE.md、批准依赖，以及 ChatGPT 独立复审。

**（2026-12-03）Phase 8 开发 + Phase 5/6/7/8 集中独立审查与整改已完成，工作已停止，等待 ChatGPT 独立复审**（`docs/audits/phase-6-7-8-development-and-final-review/`）。18 项 P1 已修复；最终全量回归 2244 passed / 0 failed。Phase 5/6/7/8 都**不是**本轮宣布的 PASS；P8-01 等待用户决定；没有启动 Phase 9。

**（2026-11-27 夜）DCF 两项 P1 整改及数值边界加固已完成，等待 ChatGPT 独立复审**（`docs/audits/phase-6-dcf-p1-remediation/`）。工作已停止；Phase 6、Phase 7、DCF 引擎都没有通过独立审查；Phase 8 没有开始。

**（2026-11-27 晚）Phase 6 V-21a/b/c、V-22 P1 整改 + 独立 DCF 引擎已完成，等待 ChatGPT 独立审查**（`docs/audits/phase-6-v21-v22-dcf-remediation/`）。Phase 6、Phase 7、DCF 引擎都**没有**通过独立审查；Phase 8 没有开始。

**（2026-11-27）Phase 7 P1 整改 + Phase 6 第二轮复审材料 + Phase 5/6/7 联调已完成，等待 ChatGPT 独立复审：**
1. Phase 7 四项 P1 的第二轮独立复审（`docs/audits/phase-7-review-remediation/`）；
2. Phase 6 V-15、V-16 的第二轮独立复审（`docs/audits/phase-6-second-review-package/`），以及新发现 V-21、V-22 的定级；
3. Phase 5/6/7 跨阶段联调证据的独立检查：新增 `tests/integration/phase5_phase6_phase7/`（55 项合成数据联调测试，**不是真实市场验证**）。跨阶段问题 X-01、X-02、X-04（P2，修复需要修改 Phase 5 或做设计决定，未授权）。

Phase 6、Phase 7 都**不是 PASS**；**Phase 8 没有开始**。下一阶段指令由 ChatGPT 复审后统一给出。

（2026-11-22 的记录：）
**Phase 6 复审 P1 整改已完成，等待 ChatGPT 第二轮独立复审**（`docs/audits/phase-6-review-remediation/`）。**没有开始 Phase 7**；复审通过后直接进入 Phase 7。

（Phase 6 首次交付时的记录：）**Phase 6 已交付，等待 ChatGPT 独立复审**（`docs/audits/phase-6/`）。Phase 5 已正式 PASS。

（Phase 5 整改时的记录：）**Phase 5 审查整改 R1 已完成，等待 ChatGPT 复审**（`docs/audits/phase-5-review-remediation/`）。之后的事项（真实历史数据回放、新闻源、持久化、通知模块、Phase 6）由用户决定。

（Phase 5 交付时的记录：）**Phase 5 已经交付，等待审查**（`docs/audits/phase-5/`）。

（Phase 3D 的记录：）**Phase 3D 已经交付，等待审查**（`docs/audits/phase-3d/`）。之后的方向（真实接口只读验证、持久化前置条件、下一个产品阶段）由用户决定。

（Phase 3C 的记录：）**Phase 3C 已经交付，等待审查**（`docs/audits/phase-3c/`）。审查通过后：先按单独授权做真实接口的只读验证（Longbridge、IBKR），然后进入 **Phase 3D（持续采集与监控）**，见 `docs/project/NEXT_STEP.md`。

（原记录：）**Phase 3C — Longbridge + IBKR Broker Data Integration**（范围见 roadmap 第 5 节）。
- **启动条件：** P2 通过独立验收，并获得用户对 Phase 3C 的授权和凭证。
- **第一阶段：** 隔离的测试环境，只读。
- **禁止：** 真实交易、下单、修改账户、操作正式数据库。
- **不与正式数据库迁移绑定。**

## 5. 正式数据库前置条件（没有改变）
执行任何正式库迁移之前，必须完成：离线 age 私钥备份验证 → 加密数据库备份验证 → 完整恢复演练 → 测试库升级和降级演练 → 用户单独授权。

## 6. 开发节奏
**最新规则（2026-11-21）：** 每个 Phase 完成后做独立测试和审查；全部 Phase 完成后再做综合测试；阶段内的小步骤不需要每一步都等待用户确认。

模块连续开发 → Claude 自测 → 当前 Phase 完整集成 → 完整交付包 → ChatGPT 独立审查 → 下一个 Phase。
- **P0：** 停止受影响的操作。
- **P1：** 在当前阶段内修复。
- **P2：** 登记后继续。

## 7. 状态更新规则
- 每个 Phase 交付或验收后，更新本文件和 issue-register。
- 历史审计目录不改写；状态的变化通过本文件和新的审计目录记录。
