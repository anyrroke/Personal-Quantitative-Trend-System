# 数学模型与公式说明

- 状态: IMPLEMENTED / TESTED / PENDING INDEPENDENT REVIEW
- 单位：日收益（简单收益），年化 N = 252；权重是占 NAV 的带符号比例，现金有权重但没有风险。
- 每个公式也写在对应模块的文档字符串里，并随结果输出（`formula` 字段）。

## 1. 估值（`book-v1`）

- 市值 mv_i = 数量 × 价格 × 合约乘数 × 汇率（做空为负）；NAV = Σ mv_i + Σ 现金 × 汇率
- 权重 w_i = mv_i / NAV；总敞口 = Σ|mv_i| / NAV；净敞口 = Σ mv_i / NAV
- 没有价格或汇率的持仓**不按 0 计**：列出来，状态降为 PARTIAL / INSUFFICIENT_DATA
- 平均成本法重放交易：已实现盈亏扣除买卖费用；外部资金流入流出不计入收益

## 2. 协方差（`covariance-v1`）

- 样本：S_ij = Σ_t (r_it − m_i)(r_jt − m_j) / (n − 1)
- EWMA：S_t = λ S_{t−1} + (1 − λ) r_t r_tᵀ，λ = 0.94
- Ledoit-Wolf：向 μI 收缩，δ = b² / d²，S_LW = δ μ I + (1 − δ) S
- 检查：Jacobi 特征值、条件数 λ_max / λ_min；有负特征值时截断到 ε λ_max 并标记 MODEL_INSTABILITY

## 3. 组合风险（`risk-engine-v2`）

| 指标 | 公式 |
|---|---|
| 波动率 | σ_d = √(wᵀ S w)，年化 σ_d √252 |
| Beta | β_i = cov(r_i, r_b) / var(r_b)，β_p = Σ w_i β_i |
| 历史 VaR / ES | h 日重叠窗口组合收益排序，k = ⌈n(1 − α)⌉，VaR = −R_(k)，ES = −mean(R_(1..k))；期权按标的 h 日涨跌全量重定价 |
| 参数 VaR / ES | VaR = z_α σ_d √h，ES = σ_d √h φ(z_α) / (1 − α)（正态、零均值、期权用 delta 近似） |
| 蒙特卡洛 VaR | R = L z（L Lᵀ = h S，固定种子），线性部分 wᵀR，期权全量重定价；附 95% 次序统计区间 |
| 边际 VaR | MVaR_i = z_α (S w)_i / σ_d |
| 成分 VaR | CVaR_i = w_i MVaR_i，Σ CVaR_i = VaR（Euler 分解） |
| 风险贡献 | RC_i = w_i (S w)_i / σ_d²，Σ RC_i = 1 |
| 回撤 | L_t = Π(1 + r_p)，DD_t = L_t / max_{s≤t} L_s − 1 |
| 集中度 | HHI = Σ(|w_i| / Σ|w|)²，有效数量 = 1 / HHI，前 5 大，风险 HHI |

## 4. 暴露（`exposure-v1`）

按行业 / 细分行业 / 国家 / 资产类别 / 风格 / 币种 / 主题分组：资金权重 Σ mv_i、总敞口 Σ|e_i|、净敞口 Σ e_i、风险贡献 Σ RC_i。期权按 delta 敞口计，**不按权利金**。主题可以重叠，所以主题之和不等于 100%（页面有说明）。

## 5. 压力测试（`stress-v1`）

- 因子情景：E[x | F_S = s] = Σ_xS Σ_SS⁻¹ s，相关性把冲击传到每个资产；残差带 sd = √(wᵀ(Σ_xx − Σ_xS Σ_SS⁻¹ Σ_Sx) w) × √h
- 线性情景：用户给每个资产的涨跌
- 历史重演：2008、2018Q4、2020、2022 等窗口的真实涨跌；窗口内没有历史的资产用条件期望代替（标 PROXY）
- 相关性崩溃：C′ = (1 − θ) C + θ 11ᵀ
- 期权全部用 Black-Scholes 全量重定价；VIX 冲击 → IV 变化的系数是**未校准假设**（标记）
- 输出：组合 / 资产 / 行业盈亏、最大拖累和对冲、情景回撤 (1 + 当前回撤)(1 + P&L) − 1、冲击后的风险贡献

## 6. 因子风险（`factor-risk-v2`）

- 因子：MKT=SPY，MOM/VAL/GRO/QUAL/LVOL/SIZE/SEMI/TECH = 对应 ETF − SPY，RATE = IEF
- 每个资产做岭回归：(ZᵀZ + κ n I) g = Zᵀy，b_k = g_k / sd(f_k)；输出 R²、残差波动、VIF（> 5 标记）
- 组合：b_p = Σ w_i b_i；系统性方差 b_pᵀ F b_p；残差方差 Σ w_i² var(e_i)；因子风险贡献 b_pk (F b_p)_k / 总方差
- 稳定性：前后半段重估，|b| ≥ 0.2 且符号翻转 → MODEL_INSTABILITY；样本 < 3 × 因子数 + 20 → INSUFFICIENT_SAMPLE

## 7. 风险预算（`budget-v1`）

- 用户限额（2026-12-23）：组合最大回撤 5% 为上限、4% 提醒（`budget-user-v2`）
- 检查：单资产风险贡献、行业风险贡献、主题敞口、年化波动、回撤、总 / 净敞口、现金、Beta、1 日 95% VaR；状态 WITHIN / NEAR / BREACH / UNKNOWN（算不出就是 UNKNOWN，不当作合规）
- 超限时给出调整建议：二分法求缩放比例 s 使刚好满足限额，释放的权重进现金，并重算前后风险
- ERC / 风险预算分配：循环坐标下降（Griveau-Billion, Richard & Roncalli 2013）

## 8. 优化（`optimizer-v2`）

- 可行域：单资产上下限、预算 Σx = 1、行业 / 主题上限、总敞口、换手上限、现金上下限；投影用二分（简单情形）或 Dykstra 交替投影
- 目标：MIN_VARIANCE、MEAN_VARIANCE、MAX_SHARPE（γ 网格 + 有效前沿）、MAX_DIVERSIFICATION、RISK_PARITY、TARGET_VOLATILITY（不加杠杆）
- 求解：FISTA，安全步长 1 / L（L = Hessian 的 Gershgorin 上界）
- 交易成本：c Σ(√((x_i − x0_i)² + ε²) − ε)
- 预期收益是**假设**：均衡收益 π = γ S w_eq（无观点）、收缩历史均值、或用户给定；不会用历史最佳夏普冒充预测
- 不可行在求解前（上下限与预算矛盾）和求解后（约束残差 > 1e-6）都会检测并报告 INFEASIBLE_OPTIMIZATION

## 9. 期权风险（`options-risk-v1`）

delta 股数 D = δ × m × n，美元 delta = D × S；gamma（每 1% 变动）= Γ m n S² × 0.01；vega（每个波动点）= ν m n；theta（每天）= Θ m n；名义 = m |n| S；权利金只报告，**不作为敞口**。Greeks 优先用供应商的，没有就由 IV 计算，两者都没有 → INSUFFICIENT_DATA。

## 10. 策略协同

- 方向：分数 s ∈ [−1, 1]，|s| < 0.2 → NEUTRAL，|s| ≥ 0.6 → STRONG_*，没有 → UNKNOWN（阈值在配置里）
- 一致性：不投票、不跨周期平均；长期（CTA + 1D）同号才有方向，否则 MIXED；短期（4H/1H、30M/15M）相对长期判断 CONFIRMING / WEAKENING / BREAKDOWN；15 分钟不能推翻长期结论
- 仓位：模型目标 = CTA 自己的仓位（波动目标 + ATR 止损 + 流动性上限）；风险允许 = 当前 + f*(目标 − 当前)，f* 是 [0,1] 中使交易后**所有**预算检查都不新增超限的最大值（资产、行业、主题、组合层面一起检查）；冲突按配置比例分阶段；减仓永远不被预算阻止
- 只做多的组合：CTA 的做空目标按 0% 处理，并写明原因（P11-I6）
- 市场状态：BULL_TREND / BEAR_TREND / SIDEWAYS / HIGH_VOLATILITY / LOW_VOLATILITY / TRANSITION；只按配置缩放**限额**，不改风险数值、不直接设仓位
