# CTA-1 需求原文（用户 2026-12-22 提供）

> 原样保存，供实施和验收对照。实施顺序：OTM 之后，Phase 11 之前。

PQP — Phase CTA-1：机构级 CTA 趋势跟踪量化引擎
请在现有 PersonalQuantPlatform（PQP）项目中，新增独立的 CTA (Systematic Trend Following) 趋势跟踪量化引擎。
一、总体目标
建立一个可独立运行、可回测、可解释、可扩展的系统化趋势跟踪模型。
参考经典 CTA / Managed Futures 趋势跟踪方法，包括：

1. Time-Series Momentum
2. Moving Average Trend Following
3. Donchian Channel Breakout
4. ATR / Volatility-Adjusted Position Sizing
5. Multi-Timeframe Trend Following
6. Market Regime Detection
7. Multi-Strategy CTA Ensemble
8. Portfolio-Level Risk Management

不得仅实现简单的均线交叉策略。
所有核心指标、信号、评分、仓位及回测计算必须使用 Python 确定性算法，不允许 LLM 参与数值计算或直接生成交易信号。
二、开发前置要求
首先完整审查现有代码：

* 现有技术指标引擎
* 趋势交易模块
* Factor Library
* Scanner
* Market Data Provider
* 数据库模型及迁移状态
* Backtesting Engine
* Risk Management
* Dashboard 前端
* Phase 3C / 3D / 3E 数据源集成状态

优先复用现有模块，不重复实现已有功能。
先输出架构差距分析、依赖关系和实施计划，然后执行开发。
不要覆盖、删除或破坏现有已验收模块。
三、CTA 策略模块
创建：
src/pqp/strategies/cta/
至少包含：

* config.py
* data_adapter.py
* momentum.py
* moving_average.py
* breakout.py
* volatility_target.py
* regime_detector.py
* multi_timeframe.py
* ensemble.py
* portfolio_risk.py
* position_sizing.py
* execution_signals.py
* backtest.py
* walk_forward.py
* reporting.py

3.1 Time-Series Momentum
支持：

* 20 trading days
* 60 trading days
* 120 trading days
* 250 trading days

计算不同回看周期的收益动量、波动率标准化动量及趋势方向。
避免未来数据泄漏。
3.2 Moving Average Trend
支持：

* EMA20
* EMA50
* EMA100
* EMA200
* SMA50
* SMA200

计算：

* 均线排列
* 均线斜率
* 价格与均线距离
* 多周期趋势一致性
* 均线交叉与趋势反转

3.3 Donchian Breakout
支持：

* 20日突破
* 55日突破
* 20日低点退出
* 55日低点退出

所有突破必须使用前一交易日已经完成的历史窗口，不得将当前K线未来信息引入信号。
加入 ATR 突破过滤，减少震荡行情假突破。
3.4 Volatility Targeting
支持：

* ATR
* Historical Volatility
* EWMA Volatility
* Annualized Volatility
* Volatility Target
* Risk Budget
* Position Sizing

仓位根据风险预算和波动率动态调整。
设置最大单股敞口、组合敞口和流动性约束。
不得因为低波动就无条件增加仓位。
3.5 Market Regime Detection
至少识别：

* TRENDING
* RANGING
* HIGH_VOLATILITY
* TRANSITION

综合考虑：

* ADX
* ATR
* Realized Volatility
* Moving Average Slope
* Momentum
* Breakout Strength
* Trend Persistence

输出市场状态、置信度和触发依据。
3.6 Multi-Timeframe CTA
支持：

* Daily
* 4H
* 1H
* 30M
* 15M

初始权重：

* Daily：35%
* 4H：30%
* 1H：20%
* 30M：10%
* 15M：5%

所有权重必须可配置。
区分长期趋势判断和短期执行信号。
盘前、盘后和正常交易时段数据必须独立标记，不能直接混合成同一条连续时间序列而不处理交易时段边界。
低流动性盘前数据不得直接推翻正常交易时段的长期趋势判断。
四、CTA Ensemble
整合不同策略：

* Momentum
* Moving Average
* Donchian Breakout
* Volatility-Adjusted Trend
* Multi-Timeframe

输出：

* Trend Score：0–100
* Trend Direction：LONG / SHORT / NEUTRAL
* Trend Strength
* Signal Confidence
* Market Regime
* Entry Reference
* Exit Reference
* Stop Reference
* Suggested Risk Budget
* Suggested Position Size

不同策略信号必须可追溯。
不能将多个高度相关的指标当作完全独立的证据重复计分。
五、Portfolio Risk
加入：

* Volatility Targeting
* Maximum Drawdown Monitoring
* Correlation Matrix
* Sector Exposure
* Position Concentration
* Gross Exposure
* Net Exposure
* Risk Contribution
* Portfolio Heat

支持多股票组合及指数对冲研究。
初始只提供研究信号和模拟仓位，不接入真实券商执行。
六、CTA Backtesting
支持：

* Historical Backtesting
* Walk-Forward Validation
* Out-of-Sample Testing
* Parameter Sensitivity
* Transaction Costs
* Slippage
* Market Impact Approximation
* Gap Risk
* Survivorship Bias Controls
* Corporate Action Adjustments

输出：

* CAGR
* Sharpe
* Sortino
* Calmar
* Maximum Drawdown
* Win Rate
* Profit Factor
* Average Holding Period
* Turnover
* Exposure
* Time in Market

必须与 Buy & Hold、现有技术趋势策略及其他 CTA 策略进行公平对比。
避免 look-ahead bias、survivorship bias 和 data leakage。
不得只优化历史收益，应重点关注样本外稳定性和最大回撤。
七、Dashboard
增加独立 CTA Dashboard：

1. CTA Market Overview
2. Market Regime
3. Trend Strength Ranking
4. CTA Signal Scanner
5. Breakout Scanner
6. Momentum Ranking
7. Volatility Monitor
8. Position Sizing
9. Portfolio Risk
10. CTA Backtest
11. Strategy Comparison
12. Signal Explanation

支持按股票、行业、指数及不同时间周期筛选。
八、观察池
首批支持：
MU、NVDA、AMD、MRVL、WDC、F5、PANW、CRWD、NET、SNOW、AMZN、GOOGL、MSFT、AAPL、META、TSLA、SPY、QQQ、SMH、DIA、IWM。
同时支持后续动态添加股票。
九、工程质量与安全限制

1. 遵守当前 CLAUDE.md 和项目已有架构。
2. 不擅自修改正式数据库结构或执行正式数据库迁移。
3. 不对正式数据库执行历史数据重写。
4. 不连接真实券商执行买卖。
5. 不提交 GitHub Push。
6. 不覆盖现有已验收功能。
7. 使用独立测试数据库或内存数据完成测试。
8. 所有参数必须有配置和版本记录。
9. 所有信号必须能够解释和追溯。
10. 不允许用测试模拟结果冒充真实历史回测结果。

十、验收标准
完成：

* 单元测试
* 集成测试
* 回测正确性测试
* 无未来数据泄漏测试
* 参数稳定性测试
* 数据缺失处理测试
* 多周期时间对齐测试
* 组合风险测试
* 前端测试
* 现有系统回归测试

输出完整测试结果及失败清单。
最后生成：

1. CTA Architecture Report
2. CTA Strategy Specification
3. Backtesting Report
4. Parameter Sensitivity Report
5. Data Quality Report
6. Risk Management Report
7. Dashboard Acceptance Report
8. Existing System Regression Report

状态只能标记为 IMPLEMENTED / TESTED / PENDING REVIEW。
不得自行宣布 ACCEPTED 或 PASS，最终验收由用户决定。
十一、实施原则
不减少既定功能范围。
优先复用现有数据和指标基础设施。
采用独立模块、可配置策略和统一信号接口。
保持 PQP Local-First 架构，所有核心计算在本地完成。
先实现完整研究与回测能力，再考虑后续纸面交易集成。
执行完成后提供实际修改文件清单、测试命令、测试结果、未解决问题及下一阶段建议。
