# 下一步

## 当前（2026-12-04，Phase 5–9 复审准备 + Phase 10-L 之后）
- **工作已停止**，等待 ChatGPT 独立复审 Phase 5–10（材料：`docs/audits/phase-5-9-independent-review-preparation/`、`docs/audits/phase-10-local-deployment/`；审查用 ZIP：`~/Downloads/PQP-phase5-10-review-2026-12-04.zip`）。
- 需要用户：(1) 本人把 Phase 8 / 9 / 10-L 例外条款加入 CLAUDE.md；(2) 解除 Docker 阻塞（Colima VM 镜像下载失败）；(3) 决定数据源接入；(4) 是否批准安装 pip-audit（Python 依赖扫描）；(5) 正式库备份 / 迁移 / 灾难恢复演练仍需单独授权。
- 没有启动 Phase 10-C（云端），没有 Git 写操作，没有正式数据库操作。

## 当前（2026-12-03 晚，Phase 9 实现之后）
- **Phase 9 Research Dashboard 已实现**（服务层、REST / WebSocket、认证、React 前端、报告与任务），等待 ChatGPT 独立复审；见 `docs/audits/phase-9-research-dashboard/NEXT_STEP.md`。
- 需要用户：把 Phase 8 / 9 条款加入 CLAUDE.md（P8-01、P9-01）；决定数据源接入；持久化认证需要迁移授权。
- 没有启动 Phase 10，没有 Git 写操作，没有正式数据库操作。

## 当前（2026-12-03 稍后，Phase 5–8 针对性整改 + Phase 9 启动检查之后）
- **工作已停止。** 需要用户：(1) 本人在 CLAUDE.md 加入 Phase 8 / Phase 9 例外条款（拟议文字见 `docs/audits/phase-9-research-dashboard/evidence/claude-md-proposed-phase9-exception.md` 和上一轮的 Phase 8 条款）；(2) 批准应用 Phase 8 补丁；(3) 批准 Phase 9 依赖（`docs/audits/phase-9-research-dashboard/evidence/dependency-request.md`）。之后从 WP9-0 开始。
- 没有启动 Phase 10，没有 Git 写操作，没有正式数据库操作，没有安装依赖。

## 当前（2026-12-03，Phase 8 开发与集中审查完成后）
- **工作已停止**，等待 ChatGPT 独立复审 Phase 5/6/7/8（重点见 `docs/audits/phase-6-7-8-development-and-final-review/NEXT_STEP.md`）。
- **需要用户决定**：P8-01（CLAUDE.md 是否加入 Phase 8 例外条款，拟议文字在 `docs/audits/phase-6-7-8-development-and-final-review/evidence/claude-md-proposed-phase8-exception.md`）；R5-06 是否授权修改 Factor Library；RR-06 Phase 8 是否引入交易日历。
- **没有启动 Phase 9**，没有 Git 写操作，没有正式数据库操作。

## 补充登记（2026-11-27）：ESROS 策略设计（不改变当前开发顺序）
- 新登记 **Extreme Selloff Reversal Options Strategy（ESROS，极端放量急跌反转期权策略，R-16）**：设计见 `docs/project/esros-strategy-design.md`，路线图第 9 节，问题 ES-01 至 ES-22，记录在 `docs/audits/esros-registration-2026-11-27/`。
- **只登记设计，没有任何代码，没有授权开发。** 当前任务优先级不变：先完成 P2 数据基础（正式验收）以及 Phase 6、Phase 7 的复审和整改；之后由用户决定是否授权 ESROS-D1。
- ESROS-D1 之前需要用户决定：期权和日内数据源（ES-05、ES-03、L-14）；P2 状态描述的不一致（ES-22）。

## 当前（2026-11-22，Phase 7 交付后）
- **Phase 7 回测与策略验证已经交付**（纯计算，只用合成数据），**等待 ChatGPT 独立复审**，见 `docs/audits/phase-7/`（审查重点见该目录的 NEXT_STEP.md）。
- **Phase 6 仍然不是正式 PASS**（V-15、V-16 等待第二轮复审）。
- **没有开始 Phase 8。**

## 较早的记录（2026-11-22，Phase 7 开始时）
- 用户决定允许 **Phase 7 回测与策略验证**独立开始开发（`docs/audits/phase-7/`），不因 Phase 6 第二轮复审材料暂时无法上传而停止整个项目。
- **Phase 6 不是正式 PASS**：V-15、V-16 等待第二轮独立复审。Phase 7 中的 Phase 6 估值信号默认 DISABLED，或以 UNVERIFIED 状态接入。
- Phase 7 完成后停止，不开始 Phase 8。

## 较早的记录（2026-11-21，Phase 6 复审 P1 整改后）
- **Phase 6 第一轮独立复审要求 P1 整改**（V-04 已接受）。两项 P1（V-15、V-16）已修复，**等待第二轮复审**，见 `docs/audits/phase-6-review-remediation/`。
- **没有开始 Phase 7。** 复审通过后直接进入 Phase 7。

## 较早的记录（Phase 6 交付后）
- **Phase 6 估值与泡沫识别已经交付**（纯计算，只用合成数据），**等待 ChatGPT 独立复审**，见 `docs/audits/phase-6/`（审查重点见该目录的 NEXT_STEP.md）。
- **没有开始 Phase 7。** 复审通过后直接进入 Phase 7 Backtesting & Strategy Validation。

## 较早的记录（Phase 6 开始时）
- **Phase 5 正式 PASS**（3 项 P1 整改通过第二轮独立复审）。
- **Phase 6 估值与泡沫识别进行中**，见 `docs/audits/phase-6/`。完成后提交交付包，等待 ChatGPT 独立复审；**复审通过前不开始 Phase 7**。复审通过后直接进入 Phase 7，不再做大型设计审查。

## 较早的记录（Phase 5 审查整改 R1 完成后）
- **Phase 5 有条件通过 ChatGPT 独立审查，E-10 已接受。** 要求的 3 项 P1 整改（P1-A 指标历史长度、P1-B VIX 单项回归测试、P1-C 风险等级与复核状态绑定）已经完成，**等待 ChatGPT 复审**，见 `docs/audits/phase-5-review-remediation/`。复审通过前不是正式 PASS。
- **开发流程：** 每个 Phase 完成后做独立测试和审查，全部 Phase 完成后再做综合测试；阶段内的小步骤不需要逐步等待确认。
- 之后的事项仍然需要用户决定或单独授权（见下面的列表；真实历史回放还依赖 E-19 的宏观数据时点语义）。**不自行启动 Phase 6。**

## 较早的记录（Phase 5 交付后）
- **Phase 5 量化智能引擎已经交付**（纯计算，只用合成数据和模拟新闻测试），**等待 ChatGPT 独立审查**，见 `docs/audits/phase-5/`（审查重点见该目录的 NEXT_STEP.md）。
- **之后的事项都需要用户决定或单独授权：**
  - 用真实历史数据回放（E-04）；
  - 新闻源（E-05）、SEC 和 FRED 的启用，以及估值和期权数据（E-08）；
  - 预警记录的持久化（E-13）；
  - 通知模块；
  - Phase 6。
- **不自行启动 Phase 6，不连接真实券商，不做持久化，不提供任何交易功能。**

## 较早的记录（Phase 3D 交付后）
- **Phase 3D 已经交付**（持续采集与监控，只在内存中运行，只用伪造数据源），**等待 ChatGPT 独立审查**，见 `docs/audits/phase-3d/`。
- **之后的事项都需要用户决定或单独授权：**
  - 真实接口的只读验证（C-01、C-02、C-03）；
  - 持久化的前置条件：灾难恢复、离线私钥验证、0004 和 0005 的测试库演练；
  - 下一个产品阶段。
- **不自行启动 Phase 4，也不开始持久化或真实接口接入。**

## 较早的记录（Phase 3C 交付后）
- **Phase 3C 已经交付**（Longbridge + IBKR + RockFlow，只读，只用模拟数据测试），**等待 ChatGPT 集中审查**，见 `docs/audits/phase-3c/`。
- **审查通过后，以下事项都需要单独授权：**
  1. Longbridge 真实接口的只读验证（C-01）；
  2. IBKR 真实接口的只读验证（C-02）；
  3. RockFlow：先批准"独立进程加模拟交易账户"的方案（C-03）；
  4. **Phase 3D（持续采集与监控）：** 实时流监管（C-09）、IBKR 推送（C-07）、持久化（依赖 0004、0005 和灾难恢复前置条件）。

---

## 原记录：Phase 3C — Longbridge + IBKR Broker Data Integration

**截至：** 2026-11-21

背景见 [project-status.md](project-status.md)、[project-roadmap.md](project-roadmap.md) 第 5 节、[issue-register.md](issue-register.md)。

## 启动条件
1. **P2（路线图 Phase 4）通过 ChatGPT 独立审查。** 审查材料在 `docs/audits/p2-independent-review/`。
2. **用户给出 Phase 3C 的正式开发指令。** 用户已说明，审查通过后会直接启动，不再另设准备阶段。
3. **券商凭证由用户配置在环境变量或 `.env` 中，Claude 不读取它们的值。** 没有凭证时，只能用替身（fakes 和 MockTransport）开发和测试，live 测试保持 deselect。

## 开发范围（第一阶段：隔离环境、只读）
| 方面 | 内容 |
|---|---|
| 接入 | Longbridge 和 IBKR 行情适配器（`providers/longbridge.py`、`providers/ibkr.py`），实现现有的能力接口：`QuoteSnapshotProvider`、`QuoteStreamProvider`、`HistoricalBarsProvider` |
| 行情 | 实时行情（快照和 WebSocket 推送）和历史行情 |
| OHLCV | K 线时间戳按 CLAUDE.md 4.3 的约定对齐；价格口径如实标注；数据完整性用交易日历做缺失检测 |
| 时间 | 时间戳统一为 UTC；验证时区和夏令时；计算延迟（`received_at - source_ts`） |
| 交叉验证 | 与 yfinance 和另一家券商比对价格和成交量；超出阈值时写入 dq 事件（只在测试库） |
| 统一接口 | 通过现有的 ProviderRegistry 和 ProviderDescriptor 声明能力，不按供应商名称硬编码；`verify()` 必须真实调用接口才能报告 OK |
| 健壮性 | 统一的错误分类、限流（复用 P2 的共享限流器和按请求获取许可）、断线重连、心跳和看门狗、优雅退出 |
| 测试与报告 | 契约测试（`tests/contracts/provider_contract.py`）、替身测试、`tests/live` 下只读的 live 测试（需要单独授权）、数据质量报告 |

## 依赖确认
- **复用：**
  - Provider 架构：base、registry、errors、config；
  - P2 R2 的 `JsonHttpClient` 模式、`RateLimiterRegistry`、`ProviderRegistry.create(**adapter_options)`；
  - 质量规则 bars-v2 和准入 `load_bars`；
  - `pqp.calendar`。
- **不依赖：** 0004 和 0005 迁移、正式数据库。**Phase 3C 不和任何正式库迁移绑定。**
- **需要用户决定或提供：**
  - Longbridge 和 IBKR 的账户及行情权限（例如美股实时行情权限）；
  - IBKR 的接入方式（TWS 或 IB Gateway，只读的 API 设置）；
  - SDK 依赖：安装前需要单独批准。

**已知的相关问题：**
- I-11（限流器绑定事件循环）：常驻的行情 worker 只有一个事件循环，不受影响；如果 3C 需要跨事件循环复用，应先修复。
- I-13（日配额只在内存中计数）：如果券商接口有日配额，需要处理。

## 严格禁止（第一阶段）
- 真实交易、下单、改单、撤单；修改账户。CLAUDE.md 10.5 继续有效。
- 操作正式数据库，执行 0004 或 0005。
- 在没有单独授权的情况下调用真实券商接口；读取凭证的值。
- 执行 Git 操作。
- 在没有批准的情况下安装依赖。
