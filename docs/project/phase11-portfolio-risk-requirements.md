# Phase 11 需求原文（用户 2026-12-22 提出，排在 OTM、CTA-1 之后；尚未开始）

PQP Phase 11 — Institutional Portfolio Risk, Optimization & Strategy Coordination Engine
一、总体开发目标
在现有 PersonalQuantPlatform 项目中，新增完整的机构级投资组合风险管理、组合优化及策略风险联动系统。
参考 BlackRock Aladdin、JPMorgan Spectrum 等机构投资管理平台的工作流，建立：
Portfolio Data
→ Exposure Analysis
→ Risk Analytics
→ Stress Testing
→ Factor Risk
→ Portfolio Optimization
→ Strategy Coordination
→ What-if Simulation
→ Risk Reporting
本阶段必须同时开发：

1. Portfolio Data Management
2. Portfolio Exposure Analysis
3. Portfolio Risk Engine
4. Stress Testing Engine
5. Factor Risk Engine
6. Risk Budget Engine
7. Portfolio Optimization Engine
8. Options Portfolio Risk
9. What-if Portfolio Simulator
10. Portfolio Risk Dashboard
11. Portfolio-Level Strategy & CTA Risk Coordination Engine

本阶段不允许只完成 Dashboard 外观而缺少实际计算逻辑。
所有风险计算、策略协调、权重优化和风险预算判断必须使用 Python 确定性算法完成。
LLM 不得直接计算风险数值、组合权重、策略信号或交易决策。
二、开发前必须执行的检查

1. 检查项目当前真实路径、CLAUDE.md 和全部开发约束。
2. 检查 Git 工作区状态，禁止覆盖用户已有修改。
3. 检查现有数据库 schema、数据模型、行情接口、因子库、DCF、CTA、多周期趋势、OQI 期权模块及 Dashboard。
4. 检查已完成的 Phase 和当前真实测试状态。
5. 生成现有模块复用清单。
6. 识别 CTA、Multi-Timeframe、Options Momentum、DCF 与 Portfolio 之间现有接口。
7. 设计模块间数据契约和依赖关系。
8. 识别需要新增的模块及需要修改的现有模块。
9. 先建立实施计划，再按依赖顺序开发。

禁止重复开发已经存在的功能。
如果已有模块的能力不足，优先扩展兼容接口，不得直接删除、替换或缩减已有功能。
三、核心模块开发
Module 1 — Portfolio Data Management
建立统一投资组合数据模型。
支持：

* US Stocks
* ETFs
* Cash
* Listed Options
* Multi-currency assets
* Long / Short positions（配置控制）

支持导入或录入：

* 持仓数量
* 成本基础
* 当前市场价值
* 交易记录
* 现金余额
* 交易费用
* 资产币种
* 估值时间戳

区分：

* Actual Portfolio
* Manual Portfolio
* Paper Portfolio
* Model Portfolio
* What-if Portfolio

要求：

1. 研究 Watchlist 不得自动变成实际持仓。
2. 实际持仓、模拟持仓和优化建议必须隔离。
3. 支持持仓历史快照。
4. 支持组合净值曲线。
5. 支持已实现和未实现盈亏。
6. 支持交易费用和现金流调整。
7. 支持多币种资产换算。

禁止自动连接券商账户执行交易。
Module 2 — Portfolio Exposure Engine
建立组合暴露分析系统。
实现：

* Sector Exposure
* Industry Exposure
* Geographic Exposure
* Asset Class Exposure
* AI Theme Exposure
* Semiconductor Exposure
* AI Infrastructure Exposure
* AI Application Exposure
* Growth / Value Exposure
* Market Beta Exposure
* Interest Rate Sensitivity
* Currency Exposure

支持多标签主题分类。
例如：
NVDA：

* Semiconductor
* AI Infrastructure
* Growth
* Momentum

MU：

* Semiconductor
* Memory
* AI Infrastructure
* Cyclical

MSFT：

* AI Application
* Cloud Computing
* Growth

必须防止主题暴露重复计入总资产权重。
分别输出：

* Capital Weight
* Gross Exposure
* Net Exposure
* Factor Exposure
* Risk Contribution

所有分类必须记录来源、版本和更新时间。
Module 3 — Portfolio Risk Engine
实现以下确定性风险模型：

1. Historical Volatility
2. Annualized Volatility
3. Covariance Matrix
4. Correlation Matrix
5. Portfolio Beta
6. Historical VaR
7. Parametric VaR
8. Monte Carlo VaR
9. Expected Shortfall / CVaR
10. Marginal VaR
11. Component VaR
12. Risk Contribution
13. Maximum Drawdown
14. Rolling Drawdown
15. Concentration Risk

支持：

* 95% / 99% 置信水平。
* 1-day / 5-day / 10-day 风险窗口。
* 60 / 120 / 252 日历史窗口。
* Ledoit-Wolf 等协方差收缩方法。

要求：

* 检查协方差矩阵数值稳定性。
* 正确处理缺失行情、停牌和非同步交易日。
* 避免未来数据泄漏。
* 明确收益率频率和年化口径。
* 输出模型版本、输入数据版本、计算时间及数据质量状态。

Module 4 — Portfolio Stress Testing Engine
建立历史和假设市场压力测试系统。
预设情景：

* Nasdaq -5%、-10%、-15%、-20%
* S&P 500 -5%、-10%、-15%、-20%
* SOX -10%、-15%、-20%、-30%
* VIX +25%、+50%、+100%
* US 10Y Yield +25、+50、+100 bps
* USD Index +1%、+3%、+5%
* Semiconductor Sector Crash
* AI Valuation Compression
* Technology Growth Stock Selloff
* Liquidity Shock
* Correlation Breakdown

支持用户自定义组合情景。
输出：

* Portfolio P&L
* Asset-level P&L
* Sector-level P&L
* Worst Contributors
* Best Offsets
* Scenario Drawdown
* Risk Concentration Changes

区分：

* Linear Shock
* Factor-based Shock
* Historical Replay
* Nonlinear Repricing

不能简单将各资产独立跌幅相加，作为完整组合压力测试。
必须处理资产之间的相关性和共同风险因子。
Module 5 — Factor Risk Engine
实现：

* Market Factor
* Momentum
* Value
* Growth
* Quality
* Low Volatility
* Size
* Semiconductor
* Technology
* Interest Rate Sensitivity

采用：

* Multiple Linear Regression
* Rolling Factor Regression
* PCA
* Factor Covariance Analysis

输出：

* Factor Exposure
* Factor Return Contribution
* Factor Risk Contribution
* Rolling Factor Exposure
* Residual Risk

处理因子共线性、样本不足、模型稳定性问题。
不得把统计相关性直接解释为因果关系。
Module 6 — Risk Budget Engine
支持用户定义：

* Maximum Single-Stock Risk Contribution
* Maximum Sector Risk Contribution
* Maximum Theme Exposure
* Maximum Portfolio Volatility
* Maximum Portfolio Drawdown Threshold
* Maximum Gross Exposure
* Maximum Net Exposure
* Cash Reserve Requirement

支持：

* Risk Parity
* Equal Risk Contribution
* Risk Budget Allocation

例如：

* 单一股票风险贡献上限 25%。
* 半导体行业风险贡献上限 45%。
* 年化组合波动率目标 15%。

以上仅作为可配置示例，不得硬编码为永久规则。
当超限时输出：

1. 超限对象。
2. 当前风险值。
3. 允许风险值。
4. 主要风险贡献来源。
5. 可能的风险调整方案。
6. 调整前后的组合风险对比。

Module 7 — Portfolio Optimization Engine
实现：

1. Minimum Variance
2. Mean-Variance Optimization
3. Maximum Sharpe Ratio
4. Risk Parity
5. Maximum Diversification
6. Target Volatility
7. Constrained Portfolio Optimization

支持约束：

* 单资产最低/最高权重。
* 行业权重上限。
* 主题权重上限。
* 最低现金比例。
* 禁止做空或允许做空。
* 交易成本。
* 滑点。
* 换手率限制。
* 当前仓位与目标仓位偏离限制。

必须处理：

* 预期收益估计误差。
* 协方差矩阵不稳定。
* 组合过度集中。
* 不可行优化约束。
* 交易成本侵蚀收益。
* 优化结果参数敏感性。

提供优化前后对比。
不得把历史最高 Sharpe 直接当作未来预期收益。
优化结果只能作为模拟配置方案，不得自动下单。
Module 8 — Options Portfolio Risk
与现有 OQI 期权模块连接。
支持：

* Delta Exposure
* Gamma Exposure
* Vega Exposure
* Theta Exposure
* Options Notional
* Underlying Exposure
* Expiration Concentration
* Strike Concentration
* Implied Volatility Shock
* Volatility Surface Shock

支持股票、ETF、期权混合组合的风险分析。
要求：

1. 使用实际合约乘数。
2. 正确区分买入和卖出合约。
3. 处理不同到期日和行权价。
4. 支持标的价格变化及 IV 变化的联合情景。
5. 不能仅以期权市值代替期权风险敞口。
6. 缺少可靠 Greeks 或 IV 数据时必须标记数据不足。
7. 不得伪造 Greeks 或期权风险结果。

Module 9 — What-if Portfolio Simulator
建立独立模拟引擎。
用户可以调整：

* 股票数量
* 仓位比例
* 现金比例
* 期权合约数量
* 目标配置权重

实时重新计算：

* Portfolio Volatility
* Beta
* VaR
* ES
* Risk Contribution
* Sector Exposure
* Theme Exposure
* Stress Test Results
* Expected Return Assumptions

提供 Before / After 对比。
模拟操作不得修改正式持仓、交易记录或券商账户。
四、Module 10 — Portfolio Risk Dashboard
在现有 Dashboard 中增加 Portfolio Risk 页面。
至少包括：

1. Portfolio Overview
2. Asset Allocation
3. Sector & Theme Exposure
4. Correlation Heatmap
5. Risk Contribution Chart
6. Historical VaR / ES
7. Stress Testing Matrix
8. Factor Exposure
9. Portfolio Optimization
10. What-if Simulator
11. Risk Budget Alerts
12. Data Quality Status

所有图表必须来源于真实计算结果。
支持资产级、行业级、主题级和整个组合的风险钻取。
五、Module 11 — Portfolio-Level Strategy & CTA Risk Coordination Engine
这是本阶段新增的核心联动功能。
目标：
将现有 CTA Trend Following、Multi-Timeframe Trading、Options Momentum、Fundamental / DCF 与 Portfolio Risk Engine 连接。
形成：
Strategy Signals
→ Portfolio Risk Evaluation
→ Risk Budget Check
→ Strategy Coordination
→ Portfolio Adjustment Simulation
→ Risk-adjusted Recommendations
必须坚持：
策略信号负责判断资产机会，Portfolio Risk Engine 负责判断组合风险，Strategy Coordination Engine 负责协调两者。
Portfolio Risk Engine 不得依赖任何单一策略的买卖信号。
11.1 Strategy Signal Adapter
建立统一策略信号接口。
接入：
A. CTA Engine

* Long-term Trend
* Medium-term Trend
* Moving Average Trend
* Time-Series Momentum
* Donchian Breakout
* Volatility Targeting
* Market Regime

B. Multi-Timeframe Engine

* 4H Trend
* 1H Trend
* 30m Trend
* 15m Trend
* Trend Confirmation
* Trend Breakdown
* Support / Resistance State

必须复用现有多周期模块的实际计算结果，不得重复实现一套冲突的趋势算法。
C. Options Momentum Engine

* IV / RV
* IV Rank / Percentile
* Call / Put Volume
* Open Interest Changes
* Options Flow
* Greeks
* Expiration Concentration
* Volatility Skew

数据缺失时标记 UNKNOWN，不得默认看涨或看跌。
D. Fundamental / DCF Engine

* Intrinsic Value
* Reverse DCF
* Valuation Gap
* Revenue Growth
* EPS Growth
* Margin Trend
* Financial Quality
* Valuation Scenario

DCF 结果作为中长期估值参考，不得直接等同于短期交易信号。
11.2 Strategy Signal Normalization
将不同策略输出转换为统一结构。
每条信号至少包括：

* Instrument
* Strategy Name
* Signal Direction
* Signal Strength
* Confidence / Model Score（仅当模型实际提供）
* Time Horizon
* Data Timestamp
* Model Version
* Input Data Version
* Signal Validity
* Risk Context
* Explanation

统一信号方向：

* STRONG_BULLISH
* BULLISH
* NEUTRAL
* BEARISH
* STRONG_BEARISH
* UNKNOWN

时间周期：

* Intraday
* Short-term
* Medium-term
* Long-term

必须保留原始策略信号，标准化不能覆盖或篡改原始输出。
禁止把不同时间周期的信号直接平均成一个没有时间含义的分数。
11.3 Multi-Strategy Consensus Engine
分析不同策略之间的一致性和冲突。
例如：
MU：

* CTA：中长期看涨。
* 4H：看涨。
* 30m：转弱。
* 15m：看跌。
* Options Momentum：中性。
* Fundamental：估值偏高。

系统应该输出：

* Long-term Trend: Bullish
* Short-term Trend: Weakening
* Options Confirmation: Neutral
* Fundamental Valuation: Expensive
* Overall Signal Alignment: Mixed

必须提供：

* Signal Agreement
* Signal Conflict
* Time Horizon Conflict
* Signal Freshness
* Data Quality Warning

不能简单采用多数投票。
不能让短期 15m 信号直接推翻有效的长期 CTA 逻辑，也不能让长期看涨信号忽略短期风险。
11.4 Portfolio Risk-aware Strategy Coordination
这是最重要的联动逻辑。
策略产生机会信号后，必须先经过组合风险评估。
评估内容：

1. 当前资产权重。
2. 当前资产风险贡献。
3. 所属行业风险贡献。
4. 所属主题风险贡献。
5. 组合整体波动率。
6. 组合 Beta。
7. 当前 VaR / ES。
8. 相关性和集中度。
9. 当前风险预算使用率。
10. 新增仓位后的边际风险变化。

例如：
当前：

* MU、NVDA、AMD、MRVL 的 CTA 中长期趋势均为看涨。
* MU 的 4H 和 30m 趋势开始走弱。
* NVDA 的看涨期权动量减弱。
* 半导体行业风险贡献已经达到 55%。
* 用户设置的半导体风险预算上限为 45%。

系统不得因为四只股票都出现 CTA 看涨信号就自动增加整个半导体板块仓位。
应该：

1. 识别半导体行业风险预算超限。
2. 识别每只股票的边际风险和风险贡献。
3. 分析 MU 短期趋势恶化对新增仓位时机的影响。
4. 分析 NVDA Options Momentum 转弱对其策略确认度的影响。
5. 评估其他行业和低相关资产的风险分散作用。
6. 计算不同仓位调整方案。
7. 生成调整前后风险对比。
8. 提供可解释的风险调整建议。

11.5 Risk-adjusted Position Sizing
建立组合级仓位建议引擎。
根据：

* CTA Signal
* Trend Strength
* Volatility
* ATR
* Asset Correlation
* Marginal Risk
* Risk Budget
* Portfolio Concentration
* Market Regime

计算风险调整后的目标仓位。
建议使用：

* Volatility Targeting
* ATR-based Position Sizing
* Risk Budget Allocation
* Correlation-adjusted Position Sizing
* Portfolio-level Exposure Constraints

目标：
强趋势不等于无限增加仓位。
当行业风险预算已经用满时，即使单只股票出现强烈看涨信号，也必须检查是否有其他资产需要降低风险，或者是否应该暂时不新增风险。
输出：

* Model Target Weight
* Current Weight
* Suggested Weight Change
* Marginal Risk Change
* Risk Budget Utilization
* Position Sizing Explanation

所有仓位必须受用户设定的风险约束。
11.6 CTA Market Regime 与 Portfolio Risk 联动
将 CTA Market Regime 接入组合风险引擎。
支持：

* Bull Trend
* Bear Trend
* Sideways / Range
* High Volatility
* Low Volatility
* Transition

根据市场环境调整风险评估参数。
例如：
High Volatility：

* 重新评估波动率目标。
* 降低允许的风险预算或触发用户预设的风险限制。
* 检查高 Beta 资产的集中度。
* 增加压力测试频率。

Sideways / Range：

* 检查趋势策略的反复交易风险。
* 检查策略换手率和交易成本。
* 避免把短期突破误判为持续趋势。

Bear Trend：

* 重新评估多头资产风险。
* 检查组合回撤和相关性变化。
* 模拟降低风险后的组合结果。

不能硬编码所有市场环境下的仓位比例。
所有 Regime-to-Risk 映射必须可配置、可测试、可解释。
11.7 Strategy Conflict Resolution
建立独立冲突处理机制。
例如：

* CTA 长期看涨，但 4H 趋势破坏。
* CTA 看涨，但 Options Momentum 转弱。
* CTA 看涨，但 DCF 显示估值极端偏高。
* CTA 看涨，但行业风险预算已超限。
* 多周期全部看涨，但市场处于高波动状态。

系统应区分：
A. Opportunity Conflict
不同策略对资产方向判断不一致。
B. Timing Conflict
长期看涨，但短期入场条件不成熟。
C. Valuation Conflict
趋势强，但估值和基本面存在较大风险。
D. Portfolio Risk Conflict
资产机会存在，但组合无法承受更多同类风险。
E. Data Conflict
不同供应商或不同策略的数据不一致。
输出冲突类型、涉及策略、冲突原因和建议处理方式。
不能通过一个简单的加权分数掩盖重大风险冲突。
11.8 Strategy-to-Portfolio What-if Simulation
用户可以模拟：

* 新增 MU 5%。
* 减少 NVDA 3%。
* 增加 SPY 5%。
* 增加现金 10%。
* 降低半导体组合总权重。
* 在不增加总风险预算的情况下替换资产。

系统重新计算：

* Portfolio Volatility
* VaR / ES
* Sector Risk Contribution
* Theme Exposure
* Correlation
* Beta
* Drawdown Scenarios
* Risk Budget Utilization
* CTA Alignment
* Multi-Timeframe Alignment
* Options Risk Exposure

必须展示：
Before / After / Difference。
模拟结果不能直接改变实际持仓。
11.9 Strategy Coordination Dashboard
新增 Strategy Coordination 页面。
至少包括：

1. Portfolio Strategy Overview
2. CTA Signal Matrix
3. Multi-Timeframe Trend Matrix
4. Options Momentum Confirmation
5. Fundamental / DCF Context
6. Strategy Conflict Monitor
7. Portfolio Risk Budget Monitor
8. Sector Risk Concentration
9. Risk-adjusted Position Sizing
10. Strategy-to-Portfolio What-if Simulator
11. Suggested Risk Adjustments
12. Signal Freshness / Data Quality

支持按：

* Instrument
* Sector
* Theme
* Strategy
* Time Horizon
* Risk Level

筛选。
每条建议必须可以追溯至原始策略输出和组合风险计算。
11.10 联动逻辑测试
必须覆盖以下情景：
Scenario A：
CTA 看涨，所有多周期趋势确认，组合风险预算充足。
预期：
可以产生符合风险预算的目标仓位建议。
Scenario B：
CTA 看涨，但半导体风险预算超限。
预期：
不得无条件增加半导体总风险。
Scenario C：
CTA 长期看涨，但 MU 的 4H 和 30m 转弱。
预期：
标记 Timing Conflict，重新评估入场时机和新增仓位。
Scenario D：
NVDA CTA 看涨，但 Options Momentum 明显转弱。
预期：
标记 Confirmation Conflict，不能将期权动量下降解释成必然反转。
Scenario E：
CTA 看涨，但 DCF 显示估值显著高于合理估值区间。
预期：
显示 Valuation Conflict，不直接否定趋势信号。
Scenario F：
多个策略看涨，但组合 Beta 和 VaR 已超出用户设定阈值。
预期：
Portfolio Risk Constraint 优先于新增仓位建议。
Scenario G：
市场 Regime 从 Bull Trend 转换为 High Volatility。
预期：
重新计算组合风险预算使用情况和目标仓位。
Scenario H：
某策略数据过期或行情缺失。
预期：
该策略标记 UNKNOWN / STALE，不能使用旧信号伪装成最新确认。
Scenario I：
某个新仓位降低了单只资产风险，但增加了行业集中度。
预期：
系统同时检查资产级、行业级和组合级风险，不允许只看单一指标。
六、Strategy Coordination 总体设计原则
必须采用分层架构：
Layer 1 — Independent Strategy Engines
CTA / Multi-Timeframe / Options Momentum / Fundamental & DCF 独立运行。
Layer 2 — Strategy Signal Adapter
将原始策略结果标准化，但保留原始数据和模型版本。
Layer 3 — Portfolio Risk Engine
独立计算组合风险，不依赖策略买卖方向。
Layer 4 — Strategy Coordination Engine
将策略机会和组合风险结合，进行冲突识别和仓位协调。
Layer 5 — Optimization & What-if
计算符合风险预算的替代配置方案。
Layer 6 — Reporting & Monitoring
展示风险、策略冲突、风险预算和模拟结果。
禁止形成循环依赖。
例如：
Portfolio Risk Engine 不得调用 CTA 信号决定自己的风险数值。
CTA 也不得直接修改 Portfolio 的真实持仓。
Strategy Coordination 只能生成研究建议和模拟目标配置。
七、数据质量、模型治理和可解释性
所有模块必须记录：

* Calculation Timestamp
* Data Timestamp
* Data Source
* Model Version
* Configuration Version
* Input Snapshot
* Calculation Status
* Data Quality Status

对以下情况进行明确标记：

* Missing Data
* Stale Data
* Incomplete History
* Invalid Price
* Corporate Action Adjustment
* Insufficient Sample Size
* Model Instability
* Unsupported Asset Type
* Infeasible Optimization

不能静默填补数据并生成看似正常的结果。
策略信号必须具备有效期和过期处理机制。
八、前端体验要求
在现有 Dashboard 内集成：

1. Portfolio Risk
2. Exposure Analysis
3. Stress Testing
4. Factor Risk
5. Risk Budget
6. Portfolio Optimization
7. Options Risk
8. What-if Simulator
9. Strategy Coordination

用户应能从组合层级逐步钻取到行业、资产和策略层级。
例如：
Portfolio Risk
→ Semiconductor Exposure
→ NVDA / MU / AMD / MRVL
→ CTA / Multi-Timeframe / Options Momentum
→ Individual Risk Contribution
→ What-if Adjustment
所有建议都要展示计算依据，不能只显示 BUY / SELL。
九、测试和验收准备
必须增加：

* Unit Tests
* Integration Tests
* Mathematical Validation Tests
* Strategy Coordination Tests
* Portfolio Risk Regression Tests
* Data Quality Tests
* Frontend Tests
* Browser Tests
* Performance Tests
* Security Boundary Tests

测试数据必须固定、可重复。
必须使用人工可验证的数学案例检查：

* Portfolio Volatility
* VaR / ES
* Risk Contribution
* Covariance
* Stress Test P&L
* Position Sizing
* Portfolio Optimization

对优化器进行边界测试和数值稳定性测试。
对策略联动进行独立测试，确保任一策略不可用时，其他策略和 Portfolio Risk Engine 仍可独立工作。
十、安全约束

1. 不得执行正式数据库迁移。
2. 不得向正式 PostgreSQL 数据库写入数据。
3. 不得执行生产初始化或持久化数据导入命令。
4. 使用隔离测试数据库、内存数据或临时测试文件。
5. 不得连接真实券商账户执行交易。
6. 不得自动下单。
7. 不得自动改变正式持仓。
8. 不得执行 GitHub Push。
9. 不得覆盖用户已有文件和修改。
10. 不得删除或缩减现有模块功能。

如需要数据库 schema 变更：

* 只生成 migration 文件。
* 输出 schema 影响分析。
* 输出回滚设计。
* 不执行正式迁移。

十一、交付要求
开发完成后必须输出：

1. 完整架构说明。
2. 新增和修改文件清单。
3. 模块复用清单。
4. 数据契约和模块依赖图。
5. 数学模型与公式说明。
6. CTA / Multi-Timeframe / Options / DCF 联动说明。
7. Portfolio Risk 计算验证报告。
8. Strategy Coordination 情景测试报告。
9. 数据质量报告。
10. 前端测试报告。
11. 性能测试报告。
12. 安全边界验证报告。
13. 未完成事项和已知限制。
14. 独立审查所需的复现命令。

开发完成后停止。
不要自行宣称最终 PASS、ACCEPTED 或正式验收通过。
最终状态只能使用：

* IMPLEMENTED
* TESTED
* PENDING INDEPENDENT REVIEW
* BLOCKED

不得自行进行 GitHub Push、正式数据库迁移、生产数据写入或真实交易操作。
