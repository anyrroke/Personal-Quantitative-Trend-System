# 买入 / 卖出研究提示 + 任意股票搜索：设计提案（待审批）

- **状态：APPROVED（用户 2026-12-19 在对话中回复"按草案批准"）。** 批准范围：A 节公式、权重、档位、门槛、新闻衰减参数，B 节搜索设计。C 节第 3 条（自动 DCF 输入）和第 4 条（开发归属）**未包含在这次批准里**，仍待决定。
- **日期：** 2026-12-19
- **性质：** 研究提示，供人工决策。**不是投资建议，不下单，不连接任何交易接口。** 在用历史数据回测验证之前，所有提示固定标为 `UNVERIFIED_SIGNAL`。
- **规则版本：** `hint-v1`（参数仍为 UNVALIDATED）

---

## A. 买入 / 卖出研究提示

### A.1 输入：只用已有模块的输出

| 分量 | 来源（已有代码） | 原始值 | 换算成 x ∈ [-1, +1] | 置信度 c |
|---|---|---|---|---|
| **V 估值** | `valuation/report.py` `ValuationReport.valuation_score`（0–100，50 = 等于 Base 情景价值） | 0–100 | `x = (score − 50) / 50` | `valuation_confidence`（上限 0.5） |
| **M 价格动量** | `factors` `MomentumResult.score`（0–100，50 中性） | 0–100 | `x = (score − 50) / 50` | `MomentumResult.confidence` |
| **O 期权情绪** | `options_intel/sentiment.py` `UnderlyingReport.components` | 各分量 [-1, 1] | `x = 0.6·directional_optimism − 0.2·downside_protection_demand − 0.2·call_crowding`（缺的分量按 0 计、权重重新归一） | 三个分量 confidence 的均值 |
| **N 新闻** | `intelligence/news.py` `classify` → `EventCluster` | direction + magnitude + evidence_type | 见 A.2（新增时间衰减） | 见 A.2 |
| **R 个股风险** | `intelligence/risk.py` `stock_risk().level` | R0–R4 | R0 +0.2 / R1 0 / R2 −0.3 / R3 −0.7 / R4 −1.0 | `coverage` |

说明：
- 期权模块里没有专门的"动量"分量；`directional_optimism`（25Δ 风险逆转 + 认沽认购成交比）是最接近的方向信号。`call_crowding` 高表示认购过度拥挤，按反向处理。
- **符号方向需在实现时用单元测试逐一锁定**（例如 `downside_protection_demand` 为正是否代表"保护需求高"），本表按字面含义拟定。

### A.2 新闻分量（新增：按时间衰减）

现有新闻模块没有单只股票的数值分，也没有时间衰减，所以要新增：

```
n_raw = Σ  sign(direction) × magnitude × w_evidence × 0.5^(age_trading_days / 3)
x_N   = clip(n_raw, −1, +1)
```

- `sign`：BULLISH +1，BEARISH −1，MIXED / UNCLEAR 0（不计入）
- `w_evidence`：CONFIRMED_FACT 1.0，ANALYST_OPINION 0.6，MEDIA_REPORT 0.4
- 半衰期 3 个交易日；只取最近 10 个交易日、且 `knowledge_time ≤ 评估时点`（防止前视）
- 同一事件簇只算一次（用簇的 magnitude）
- 置信度 `c_N = min(1, 有效事件簇数 / 3) × 0.8`（没有新闻 → 分量缺失，不按 0 计）

### A.3 合成分数

| 分量 | 基础权重 w |
|---|---|
| V 估值 | 0.30 |
| M 价格动量 | 0.20 |
| O 期权情绪 | 0.20 |
| N 新闻 | 0.15 |
| R 个股风险 | 0.15 |

```
S        = 100 × Σ(w_i · c_i · x_i) / Σ(w_i · c_i)     （只对有数据的分量求和）
coverage = Σ w_i （有数据的分量）
```

- `coverage < 0.60`，或 V 和 M 同时缺失 → **INSUFFICIENT_DATA，不给提示**。
- 分歧检查：有数据的分量里，`max(x) − min(x) ≥ 1.2` → 加 `COMPONENT_CONFLICT` 标记，并且提示向"中性"降一档。

### A.4 提示档位

| S | 提示 |
|---|---|
| S ≥ +40 | **买入提示（BUY_WATCH）** |
| +15 ≤ S < +40 | 偏多观察（LEAN_BUY） |
| −15 < S < +15 | 中性（NEUTRAL） |
| −40 < S ≤ −15 | 偏空观察（LEAN_SELL） |
| S ≤ −40 | **卖出提示（SELL_WATCH）** |

### A.5 硬性门槛（先于分数生效）

买入档（BUY_WATCH / LEAN_BUY）必须同时满足，否则最多给 NEUTRAL，并写明被哪条拦下：
1. `valuation_status` ∈ {UNDERVALUED, FAIRLY_VALUED}（估值缺失时不能给 BUY_WATCH，最多 LEAN_BUY）
2. 个股风险 ≤ R2
3. 入场安全状态 `SafetyResult.state` ∉ {CHASE, VALUE_TRAP, BEAR_RALLY}
4. 大盘风险（`regime.market_risk`）不是 R4

卖出档强制触发（不看分数）：
- 个股风险 = R4（`EXIT_THESIS_INVALIDATED`）→ SELL_WATCH
- `SEVERELY_OVERVALUED` 且动量分 < 40 → 至少 LEAN_SELL

### A.6 输出（每只股票）

```
hint, score S, coverage, rule_version,
components: [{name, x, confidence, raw, source, as_of, flags}],
reasons: 贡献最大的 3 个分量（中文一句话）,
blocked_by: 触发的门槛,
invalidation: 让提示失效的条件（如跌破观察区间、风险升到 R3）,
flags: UNVERIFIED_SIGNAL（固定）、NO_ADVICE、COMPONENT_CONFLICT?、STALE_DATA?
```

页面显示："研究提示（未经回测验证），不是投资建议"。

### A.7 验证计划（批准后另行执行）

- 用 Phase 7 回测引擎按 `knowledge_time` 回放：**动量、新闻、风险**三项有历史数据可回测。
- **期权分量无法回测**：没有历史期权链（ES-05）。**估值分量的历史 PIT 验证被 V-05 阻塞。** 这两项在验证前权重不变，但提示上会注明"期权 / 估值部分未经历史检验"。
- 达到验证标准前，状态一律 `UNVERIFIED_SIGNAL`；阈值和权重只能以新版本变更。

### A.8 前提：估值目前在实时模式下没有输入

实时模式下估值输入仓库是空的（`services/container.py:77` `InMemoryValuationInputRepository()`），估值接口返回 `not_configured`。要让 V 分量有值，必须先做"自动 DCF 输入"：从 FMP / SEC 财报算出自由现金流、股本、净债务，用 FRED 拿无风险利率，再喂给 DCF 引擎，每个数字标明来源。**没做这一步之前，提示只能靠 M / O / N / R，`coverage` 最多 0.70，且不会出现 BUY_WATCH。**

---

## B. 任意股票搜索

### B.1 现状

- 标的只来自 `config/watchlist.seed.yaml`（24 个），`instrument_id` 是种子顺序；仓库只按这个 id 查，种子外的股票完全不可见。
- `SecEdgarProvider.fetch_ticker_map()`（`sec_edgar.py:343`）已经能拉 SEC `company_tickers.json`（代码注释写着该路径 NOT VERIFIED live），但没人调用。
- FMP 有 `profile(symbol)`（含 CIK、行业、是否 ETF、市值），没有搜索接口。

### B.2 设计

1. **代码表**：启动后用 `fetch_ticker_map()` 拉一次 SEC 代码表，内存缓存 24 小时（需要 `SEC_USER_AGENT`）。拿不到时只搜种子列表，并在结果里标 `SEC_TICKER_MAP_UNAVAILABLE`。
2. **搜索接口** `GET /api/v1/instruments/search?q=`（需登录，`research:read`）：代码前缀匹配优先，其次公司名包含匹配；最多 20 条；返回 `ticker, name, cik, in_watchlist, instrument_ref`。
3. **临时标的**：种子外的股票分配临时引用 `adhoc:<TICKER>`（不占用种子 id，不写入 `ref.instruments`，映射标 `UNVERIFIED`），内存 LRU 最多 200 个，重启即清空。
4. **按需拉数**（首次打开时触发，结果缓存）：
   - 日线：Yahoo（无 Key）
   - 公司资料 / 财报：FMP `profile` / `statements`、SEC `companyfacts`（用 CIK）
   - 期权链：Cboe 延迟期权链
   - 新闻：按代码过滤已有新闻源
   - 限流沿用 `config/providers.yaml`；FMP 免费额度每天 250 次，所以同一代码 24 小时内不重复拉财报
5. **前端**：顶栏加搜索框 → 选中后打开"个股研究"页（种子股票走原路径，临时标的走 `adhoc:` 路径），页面上的估值、期权、新闻、研究提示都显示数据来源和时间。

### B.3 不做的事

- 不把搜索结果写进正式库或种子文件（加入监控列表是另一个需要审批的功能）。
- 不支持期货、加密货币；指数和 ETF 只在 SEC 代码表里有时才出现。

---

## C. 需要你决定的事项

1. **A.3 权重**（V 0.30 / M 0.20 / O 0.20 / N 0.15 / R 0.15）和 **A.4 档位阈值**（±15 / ±40）是否同意。
2. **A.5 门槛**是否同意，尤其是"估值缺失时不能给 BUY_WATCH"。
3. **A.8**：是否同时授权"自动 DCF 输入"（没有它，估值分量一直缺失）。
4. **开发归属**：`services/live_repositories.py`、`services/repositories.py`、`runtime/`、`live.py` 目前由其他会话在改。由哪一个会话实现本设计，避免多处同时写同一批文件。
5. 新闻半衰期 3 个交易日、只看 10 个交易日是否合适。

---

## D. 实现记录（2026-12-19）

| 项目 | 内容 |
|---|---|
| 代码 | `src/pqp/intelligence/hint.py`（`compute_hint`、`news_score`，规则 `hint-v1`）；`src/pqp/services/symbol_search.py`（`SymbolSearchService`） |
| 测试 | `tests/unit/hint/`：打分 32 项 + 搜索 13 项，全部通过；ruff、mypy 通过；Phase 5 / Phase 9 架构测试通过 |
| 未做 | API 接口、实时数据接线（把各模块输出喂给 `compute_hint`）、前端搜索框和提示卡片——这些要改其他会话正在修改的文件，等 C 节第 4 条决定后再做 |

文档没写明、实现时按保守方向处理的几点（如需调整请提出，改动以新规则版本发布）：
1. **个股风险、入场状态或大盘风险未知**时：不能给 BUY_WATCH，最多 LEAN_BUY（与"估值缺失"同等处理）。
2. **期权分量**：三个分量只对实际有数据的部分按权重重新归一；三个都没有时，O 分量整体缺失。
3. **强制卖出**（R4、严重高估且动量 < 40）在数据覆盖不足时也会给出，并加 `INSUFFICIENT_DATA_FORCED_SELL_ONLY` 标记；其他情况覆盖不足时不给提示。
4. **分歧降档**发生在买入门槛之前；门槛和强制卖出最后生效。
5. 新闻年龄按交易所交易日计算（`calendar_day_counter`），只计 `published_at ≤ 评估时点` 的事件。

## E. Wiring into the platform (2026-12-20)

* API (read-only, `research:read`): `GET /api/v1/search/instruments?q=&limit=` and
  `GET /api/v1/hints/{ref}` (`ref` = seed id or `adhoc:TICKER`). The path differs from section B
  (`/instruments/search`) because `/instruments/{instrument_id}` already takes that slot.
* `pqp.services.hints.HintService` feeds compute_hint from the existing analysis: momentum and
  entry safety (dual score), stock risk, market risk, news clusters (point-in-time), and the
  options-intelligence components of `LiveDataHub.options_intel`.
* **Valuation (V) is not fed.** `pqp.services.valuation` keeps Phase 6 results out of every
  decision until the independent review, deliberately without a switch, so V is always missing
  (flag VALUATION_IN_DECISIONS_DISABLED). Consequence: maximum coverage is 0.70 and a hint
  needs O (options) to reach the 0.60 threshold; BUY_WATCH cannot occur (cap LEAN_BUY).
* Options cover only `PQP_OPTION_SYMBOLS` (default SPY,QQQ,NVDA; refreshed every 15 min).
* Ad-hoc stocks: daily bars on demand from the hub's bar source (Yahoo, 6 h memory cache);
  options, news and valuation are not collected for them yet.
* Runtime: `pqp.runtime.discovery` (SEC ticker map when SEC_USER_AGENT is set). Web: top-bar
  search box, `#/hint/<ref>` page, hint card on Stock Research.
* Verified 2026-12-20 on a local no-database instance (yahoo, yahoo_news): search "app" /
  "tesla"; NVDA gave NEUTRAL +10.9 at coverage 0.70 with M/O/N/R; AAPL, TSLA and adhoc:APP gave
  INSUFFICIENT_DATA (no options).

## F. C-3 自动 DCF 输入：设计草案（2026-12-20，待审批，未编码）

**授权：** 用户 2026-12-20 授权开发 C-3，并要求"数据必须来自市面上及时的真实数据，不能有假数据"。
**估值接入提示：** 由服务端开关 `PQP_HINT_USE_VALUATION=1` 控制，默认关闭（已实现，见 E 节补充）。

### F.1 原则

1. 每个数字都来自真实数据源，记录来源、观察日期和获取时间（`Datum.source / observation_date / known_at`），沿用 Phase 6 的时点校验（PIT）。
2. **不编造、不填占位值。** 某项在所有数据源都拿不到时，标记为缺失并写明原因（例如"刚上市，不足 2 个财年"、"自由现金流为负，DCF 不适用"）。估值引擎按已有规则降级为 INSUFFICIENT_DATA 或 NOT_APPLICABLE，提示里的 V 随之缺失。这种情况无法消除，只能透明。
3. 预测类假设（增长率、利润率、WACC、永续增长）不是市场能直接买到的"真实数据"。本设计用**固定公式从真实数据推导**，公式和参数版本化（`dcf-input-v1`），推导链写进 `assumptions`，页面可查。
4. 只读、只做研究。不下单，不写生产库。缓存只在内存（或以后的本地库）里。

### F.2 真实数据：来源与备用

| 字段（`FINANCIAL_FIELDS` / `MARKET_FIELDS`） | 主来源 | 备用 | 新鲜度要求 |
|---|---|---|---|
| 营收、营业利润、EBIT、净利润、EPS、经营现金流、资本开支、折旧摊销、现金、总负债、股本、稀释股本、税率、股东权益 | SEC EDGAR companyfacts（XBRL，10-K / 10-Q 原始申报） | FMP statements（年报 / TTM） → Alpha Vantage 财报 | 最近一期申报在 `MAX_FINANCIAL_AGE_DAYS` 内 |
| 自由现金流 | 经营现金流 − 资本开支（SEC 两项原始值相减，标注推导） | FMP 现金流量表 | 同上 |
| 股价、一年前股价 | Yahoo 日线（已接入） | 长桥（需你批准 verify 后启用） | `MAX_PRICE_AGE_DAYS` 内 |
| 市值、企业价值 | 股价 × 稀释股本、+ 总负债 − 现金（推导，标注） | FMP profile / quote | 随股价 |
| 无风险利率 | FRED `DGS10`（10 年期美债收益率，日度） | 美国财政部官网收益率曲线（treasury_fiscal 已接入） | 5 个交易日内 |
| Beta | FMP profile `beta` | 用 Yahoo 日线对 SPY 自算 5 年周度回归 beta（推导，标注） | 每月 |
| 分析师一致预期（营收、EPS） | FMP `analyst_estimates` | Alpha Vantage `EARNINGS_ESTIMATES` | 每周 |
| 行业 | FMP profile | SEC submissions 的 SIC 代码 | 每季 |

数据源之间互相核对：营收、净利润、股本这三项，SEC 与 FMP 差异超过 2% 时，标记 `SOURCE_DISAGREEMENT`，采用 SEC 原始申报值。

### F.3 预测假设的推导规则（`dcf-input-v1`，需要你审批）

| 假设 | Base 情景的推导 | Bear / Bull |
|---|---|---|
| 预测期 | 5 年 | 同 Base |
| 营收增长 第 1–2 年 | 分析师一致预期营收（FMP），没有时用最近 3 年营收 CAGR（SEC） | Base −5 / +5 个百分点 |
| 营收增长 第 3–5 年 | 从第 2 年线性收敛到永续增长率 | 同 Base 规则，起点不同 |
| 营业利润率 | 最近 3 个财年营业利润率的平均值（SEC） | 最近 3 年的最低值 / 最高值 |
| 折旧摊销、资本开支占营收比 | 最近 3 年平均（SEC） | 同 Base |
| 营运资本占增量营收比 | 最近 3 年平均；为负或缺失时取 0，并标注 | 同 Base |
| 税率 | 最近 3 年有效税率平均，限制在 10%–30% | 同 Base |
| WACC | 股权成本 = DGS10 + beta × 股权风险溢价；债务成本 = 利息费用 ÷ 总负债（SEC），税后；按市值权重加权 | Base +1 / −1 个百分点 |
| 股权风险溢价 | **待你定**：(a) 固定 5.0%，作为版本化参数；(b) 每月抓取 Damodaran 公布的隐含 ERP（公开数据，真实来源，但需新增一个适配器） | — |
| 永续增长 | min(DGS10, 3.0%)，下限 1.5% | Base −0.5 / +0.5 个百分点 |
| 退出倍数（可选） | 不用。只用 DCF，避免再引入一个假设 | — |

### F.4 不适用和缺失的处理（不填假值）

- ETF、指数、银行和保险（自由现金流 DCF 不适用）：NOT_APPLICABLE，V 缺失。
- 最近 3 年自由现金流全为负：DCF 不适用，V 缺失，原因写入提示。
- 少于 2 个财年数据（例如新上市）：INSUFFICIENT_DATA。
- 财报或股价超出新鲜度要求：该项标为 STALE。数据过期时不计算 V，而不是用旧值。
- 所有缺失都写在 `missing_inputs` 里，并在页面上显示。

### F.5 实现位置（审批后）

- `src/pqp/runtime/valuation_inputs.py`（新）：按以上来源拉数据，组装 `ValuationCase`，缓存 24 小时，监控列表股票启动时预取，搜索出的股票按需拉取。
- `services/repositories.py`：新增一个实时 `ValuationInputRepository` 实现，替换实时模式下的空仓库。该文件有其他会话在改，届时先核对修改时间。
- 测试：用手工测试数据（TEST DATA）覆盖推导公式、缺失处理、来源分歧；每个数据源各做一次真实调用验证（`verify()`），需要你同意后运行。

### F.6 需要你审批的事项

1. F.3 的推导规则和 Bear / Bull 偏移量。
2. 股权风险溢价的取法：(a) 固定 5.0%，或 (b) Damodaran 月度数据。
3. 是否同意用 SEC 作为主来源、FMP / Alpha Vantage 作为备用，以及 2% 的分歧阈值。
4. 是否同意对 SEC、FMP、FRED、Alpha Vantage 各做一次真实调用验证（只读，不涉及交易）。

### E 节补充：估值开关（2026-12-20 已实现）

- `PQP_HINT_USE_VALUATION=1`（只认 "1"，服务端环境变量，不是 API 参数）开启后，V 以 UNVERIFIED 状态参与打分，标记 `HINT_VALUATION_UNVERIFIED_OPT_IN`；默认关闭，标记 `VALUATION_IN_DECISIONS_DISABLED`。
- 不改变 `/instruments/{id}/valuation` 接口的输出，`VALUATION_IN_DECISIONS` 在其他地方仍然是 DISABLED（测试覆盖）。
- C-3 完成之前，实时模式没有估值输入，所以即使开启，V 仍然缺失。

## G. 基本面多期财报模型：设计草案（2026-12-20，待审批，未编码）

**需求（用户 2026-12-20）：** 把最近几期 / 几年的财报一起放进模型评估，给出三件事：(1) 未来发展趋势和据此的估值；(2) 按当下盈利已有的估值；(3) 按当下资产已有的估值，以及每种口径能支撑的股价。

**和现有引擎的关系：** Phase 6 已有 DCF、相对估值、泡沫识别，但没有多期趋势、"不增长"盈利估值和资产估值。本模型补这三块。为了不改动正在等复审的 Phase 6 数据契约（`FINANCIAL_FIELDS`），新模型用自己的输入结构，放在新文件 `src/pqp/valuation/fundamentals.py`。它是纯计算：只依赖标准库、`pqp.core`、`pqp.calendar`，不联网，遵守 Phase 6 的架构测试。状态同样是 UNVERIFIED，规则版本 `fundamentals-v1`。

### G.1 输入：拉哪几期财报

- **年度：** 最近 5 个财年（10-K）。
- **季度：** 最近 8 个季度（10-Q），用来算 TTM（最近四个季度合计）和同比。
- **数据来源：** 和 C-3 完全相同（F.2）。SEC companyfacts 为主，FMP / Alpha Vantage 为备用，股价用 Yahoo，利率用 FRED，每个数字都带来源和时点。
- **在 Phase 6 字段之外还需要的 SEC 字段：** 流动资产、流动负债、总负债、商誉、无形资产、利息费用、存货、应收账款、研发费用。
- **数据不够时：** 不足 3 个财年时，趋势部分标 INSUFFICIENT_DATA，只给当期口径，不外推。

### G.2 趋势分析：未来发展

每项指标都给出数值、方向和置信度：

| 维度 | 指标 |
|---|---|
| 增长 | 营收 3 年 / 5 年 CAGR；最近 4 个季度营收同比；增速是在加速还是减速（近 4 季同比的斜率） |
| 盈利能力 | 毛利率、营业利润率、净利率的 5 年走势（线性斜率）；最近 TTM 相对 5 年均值的偏离 |
| 现金质量 | 自由现金流 ÷ 净利润（现金转化率），应收和存货增速是否快于营收（盈利质量预警） |
| 资本效率 | ROIC = 税后营业利润 ÷ (股东权益 + 有息负债 − 现金)，5 年走势；ROE |
| 财务稳健 | 净负债 ÷ EBITDA；利息覆盖倍数 EBIT ÷ 利息；流动比率 |
| 股东摊薄 | 稀释股本 5 年年化变化（正值表示摊薄，负值表示回购） |

**趋势结论（规则判定，不是打分）：**
- **加速增长**：营收 CAGR > 10%，近期同比还在上升，营业利润率走势 ≥ 0。
- **稳定增长**：CAGR 在 3%–10% 之间，利润率走势在 ±1 个百分点/年以内。
- **减速**：近期同比比 3 年 CAGR 低 5 个百分点以上。
- **衰退**：营收 3 年 CAGR < 0，或营业利润率连续 3 年下降。
- **盈利质量警告**：独立标记，例如现金转化率 < 0.7 连续 2 年，或应收增速比营收快 10 个百分点以上。

**趋势估值：** 把趋势结果作为 C-3 DCF 第 1–5 年的输入（替代 F.3 中"最近 3 年 CAGR"的备用规则）。分析师一致预期和历史趋势差距超过 10 个百分点时，标 `ESTIMATE_VS_HISTORY_GAP`，两者都展示，Base 取两者平均。

### G.3 当下盈利已有的估值（不含增长）

- **盈利能力价值（EPV，零增长假设）：**
  `EPV 每股 = [标准化营业利润 × (1 − 税率) ÷ WACC + 现金 − 有息负债] ÷ 稀释股本`
  - 标准化营业利润 = 当前 TTM 营收 × 5 年平均营业利润率（平滑周期）。
  - WACC、税率与 C-3 相同。
- **盈利支撑价（双口径交叉核对）：** 标准化 EPS ÷ (DGS10 + 股权风险溢价)，也就是把当前盈利当作永续不增长的债券来定价。和 EPV 相差超过 20% 时，标 `EPV_CROSSCHECK_GAP`。
- **适用条件：** 标准化营业利润 ≤ 0 时，EPV 标 NOT_APPLICABLE（亏损公司没有"已有盈利价值"），不给负数股价。

### G.4 当下资产已有的估值

- **每股账面价值：** 股东权益 ÷ 稀释股本。
- **每股有形账面价值：** (股东权益 − 商誉 − 无形资产) ÷ 稀释股本。
- **每股净流动资产（Graham NCAV，最保守的清算底）：** (流动资产 − 总负债) ÷ 稀释股本。为负时显示为负值并注明，不截断成 0。
- **ROE 调整账面价值（盈利能力支撑的账面倍数）：** 合理 P/B = ROE（5 年均值）÷ 股权成本，合理价 = 每股账面 × 合理 P/B。只在 ROE 为正、且 5 年波动小于 10 个百分点时给出。
- **适用条件：** 银行和保险以账面价值为主口径，此时不用 DCF；轻资产公司（有形账面 < 账面的 30%）在页面注明"资产口径参考意义低"。

### G.5 输出：股价支撑阶梯

同一张表并排列出每种口径对应的每股价值，以及它和当前股价的差距：

| 口径 | 含义 |
|---|---|
| 净流动资产（NCAV） | 清算底价 |
| 有形账面 / 账面 | 资产底 |
| ROE 调整账面 | 资产 + 盈利能力 |
| 盈利能力价值（EPV） | 当前盈利、零增长 |
| DCF Bear / Base / Bull（C-3） | 含未来增长 |
| 当前股价 | Yahoo，带时间 |

另外给出三个衍生值：
- **增长溢价占比** = (股价 − EPV) ÷ 股价，表示股价里有多少是在为"未来增长"付钱。
- **市场隐含增长率**：反解 DCF，使 Base 估值等于当前股价时的第 1–5 年营收增速，并和 G.2 的历史趋势对比。
- **资产保护度** = 有形账面 ÷ 股价。

### G.6 和买卖提示（V 分量）的关系

hint-v1 的 V 目前用 Phase 6 报告的 `valuation_score`。本模型**不改 hint-v1 公式**，先只在估值页和提示页展示。要不要让"增长溢价占比 / 隐含增长率 vs 历史趋势"进入 V（升级为 hint-v2），等它在历史数据上回测之后再定。

### G.7 实现位置和测试（审批后）

- `src/pqp/valuation/fundamentals.py`（纯计算）：趋势、EPV、资产估值、支撑阶梯、隐含增长率。
- 数据组装复用 C-3 的 `runtime/valuation_inputs.py`，拉取 5 个财年和 8 个季度。
- 新增接口 `GET /api/v1/instruments/{ref}/fundamentals`（只读），前端估值页加一个"基本面阶梯"卡片。
- 测试：手工 TEST DATA，覆盖各公式和边界（亏损、负净流动资产、数据不足 3 年、季度缺口、单位和股本拆分）；拿 2–3 只大盘股的真实 SEC 数据与公开财报人工核对一次（需要你同意做真实调用）。

### G.8 需要你审批的事项

1. G.2 的趋势判定阈值（10% / 3% / 5 个百分点 / 0.7）。
2. G.3 的 EPV 公式，以及"用 5 年平均利润率做标准化"。
3. G.4 的资产口径和适用条件。
4. G.6：先只展示，不进入买卖提示的打分。
5. 年度期数（5 年）和季度期数（8 季）是否合适。

## H. 实现记录（2026-12-22，用户批准"按推荐做"后实现；状态：IMPLEMENTED / TESTED，未验收）

### H.1 F 节：财报 → DCF 估值（`dcf-input-v1`）
- 纯计算：`src/pqp/valuation/dcf_inputs.py`；数据类型：`src/pqp/core/financial_inputs.py`。
- 取数：`src/pqp/runtime/valuation_inputs.py`（SEC 财报 + SIC；价格走长桥 → 盈透 → Yahoo；FRED DGS10；
  FMP beta，取不到就用一年周收益对 SPY 自算，来源标 `BETA_SELF_COMPUTED_1Y`）。
- 缓存：`src/pqp/services/live_valuation.py`（成功 24 小时，失败 10 分钟后重试）；接口 `GET /api/v1/valuation/{symbol}`。
- 映射表 `sec-metric-map-v2`：新增折旧摊销、税前利润、所得税、利息、研发、短期投资、总资产 / 总负债 / 净资产、
  商誉、无形资产、存货、应收；资本开支候选加 `PaymentsToAcquireProductiveAssets`（NVDA）；
  新增 `depreciation` / `amortization_intangibles`，没有合并折旧摊销标签时按 **da-v1** 求和（MSFT）。
- 规则补充：营运资本用经营口径 **wc-op-v1**（剔除现金、短期投资、短期借款）；**无负债规则**：2 年以上（或从未）
  报过负债标签 → 负债按 0，并标 `DEBT_ZERO_*`（PLTR）。估值和基本面阶梯共用同一函数。
- SEC 申报清单：估值采集时按公司复用 10 分钟、并发共用一次请求（JPM 17 万份申报，173 秒 → 51 秒）；
  导入流程不复用。

### H.2 G 节：基本面阶梯（`fundamentals-v1`，比草案收窄）
- `src/pqp/valuation/fundamentals.py`：NCAV、有形净资产、净资产、EPV（**近 3 年平均营业利润**，不是草案的
  "5 年平均利润率标准化"）、增长溢价（现价 − EPV）、反推隐含永续增长率、5 年趋势表。
- **未实现**：G.2 的趋势判定阈值（只给数字，不下"改善 / 恶化"结论）、季度 8 期。G.6 按草案：只展示，不进打分。

### H.3 其他缺失项
- 行业基准：`src/pqp/core/sectors.py`（`sector-map-v1`，SIC → SMH / XLK / XLF / XLE / XLU / XLP / XLY / XLV / XLI）。
- 种子文件按 R10-3 提案追加 VIX + 8 只 SPDR 行业 ETF（编号 25–33，原 1–24 不变）。
- 5 分钟线：分钟线采集加 ("5m", 30 天)。
- 市场龙头：`leaders-v1` = AAPL、MSFT、NVDA、GOOGL、AMZN、META、TSLA。
- `ENTRY_SAFETY:FUNDAMENTALS_NOT_AVAILABLE` 未处理：入场安全模型 v1 设计上就不用基本面，改它要另行审批。

### H.4 已知局限
- **资本开支长期高于折旧**时，悲观或中性情景的终值自由现金流 ≤ 0 → 该情景 NOT_MEANINGFUL → 整体"数据不足"。
  2026-12-22 实测：MU（悲观）、TSLA（悲观、中性）、WDC（悲观；中性为扣除净负债后股权价值 ≤ 0）、
  MRVL（悲观：股权价值 ≤ 0）。可选 v1.1：预测期最后一年资本开支收敛到折旧 × (1 + 永续增长)。
- 历史增长规则会低估高速成长公司（PLTR 中性 5.35 vs 现价 207）。
- 银行、保险等金融公司（SIC 6000–6799）不适用自由现金流 DCF，只给净资产 / 有形净资产。

### H.5 dcf-input-v1.1（2026-12-22 用户批准"批准 v1.1"，IMPLEMENTED / TESTED）
- 资本开支 / 营收：预测第 1 年 = 近 3 年均值，线性收敛到第 5 年 = 折旧 / 营收 × (1 + 永续增长)。
  引擎 `DCFAssumptions.capex_path`（可选，不给时行为不变）；新假设 `capex_terminal_pct_revenue` 带公式显示。
- 真实数据复核：MU 悲观 / 中性 / 乐观 = 28.68 / 466.94 / 1240.19（现价 800，高估）；TSLA 7.89 / 15.18 / 27.17；
  NVDA 81.30 / 111.82 / 151.76（现价 141.44，高估，原来严重高估）；AAPL 110.87 / 161.34 / 250.81。
- WDC、MRVL 的悲观 / 中性仍 NOT_MEANINGFUL：原因是近 3 年最差 / 平均营业利润率为负（亏损延续），不是资本开支。
- 偏空的根本原因：增长只用历史 3 年 CAGR（上限 50%），第 3–5 年就收敛到约 3%，且没有分析师预期；
  WACC 用 beta（MU 2.46 → 17%）。华尔街常用的一致预期、远期市盈率、目标价未纳入 → 见下一步设计（待批）。

### H.6 数据核对 crosscheck-v1 + 华尔街方法 street-v1（2026-12-22 用户要求；IMPLEMENTED / TESTED，未验收）
- 现金口径 cash-v1：净负债 = 有息负债 − (现金 + 短期投资)；短期投资候选加 `DebtSecuritiesCurrent`（NVDA FY2026 390.6 亿）。
- `src/pqp/valuation/crosscheck.py`：同一交易日收盘价（长桥 vs Yahoo / 盈透）、最近财年营收和净利润
  （SEC vs Alpha Vantage `INCOME_STATEMENT`，财年末 ±7 天）；差异 > 2% → 不出估值（CROSSCHECK_DISAGREE）；
  找不到第二来源 → NOT_CHECKED（照常显示并标出）。Alpha Vantage 免费版 25 次 / 天，结果随估值缓存 24 小时。
- `src/pqp/valuation/street.py`：分析师目标价中位数、远期 EPS × 行业 ETF 市盈率、远期 EPS × SPY 市盈率、
  一致预期驱动 10 年 DCF（一致预期的基年营收须与 SEC 最近财年差 ≤ 2%）、历史规则 DCF；取中位数，
  现价低于中位数 20% 以上 = 低估，高于 20% 以上 = 高估。数据：Yahoo（yfinance）一致预期，只读。
- 真实数据（2026-12-22）：核对全部一致。NVDA 中位数 368.85（现价 141.44，低估）；AAPL 235.18（342.01，高估）；
  MU 1200（800，低估；行业市盈率法 6250 为周期股失真）；MSFT 538.7 / GOOGL 331 / AMZN 237.3 / META 748（合理）；
  TSLA 47.8（391.54，高估）。
- 买卖提示的估值分 V 改用 street-v1 中位数（2026-12-22 用户决定「改用中位数」）：便宜程度
  = 100 × clamp(0.5 − (现价 / 中位数 − 1) / 2)，置信度 = 0.1 × 可用方法数，上限 0.5；估值状态 = street 结论，
  现价高于所有方法最高值 → SEVERELY_OVERVALUED。数据核对不一致时 V 缺失。NVDA 实测 V = 80.83（置信度 0.5）。
- 实时估值和提示在取数之后再定「当前时间」，否则首次请求会把刚取到的财报当成「当时未知」而全部丢掉。
- 从监控列表外的入口（如 #/stock/NVDA）打开监控列表里的股票时，提示改用监控列表编号，不再报 adhoc not found。

### H.7 个股页 K 线 + 标记中文化（2026-12-22；IMPLEMENTED / TESTED，未验收）
- `web/src/components/CandleChart.tsx`：日线（3 个月 / 6 个月 / 1 年）和 1 小时线（近 10 天）蜡烛图，
  红涨绿跌，带成交量和悬停读数；缺开高低收的 K 线不画并计数；数据沿用行情面板（长桥 → 盈透 → Yahoo）。
- `web/src/flags.ts` + `FlagList.tsx`：标记逐项显示为中文，按严重程度着色，原始代码放在「原始代码」折叠区和悬停提示里；
  状态栏、状态徽章和数据质量提示改为中文。
- 当天 FMP 达到调用上限（429），beta 退回一年周收益自算。

### H.8 提示卡动量接券商行情链 hint-live-bars-v1（2026-12-22 用户要求「先接实时行情」；IMPLEMENTED / TESTED，未验收）
- `BrokerDataService.hint_series`：5 分钟（3 天）、15 分钟（5 天）、1 小时（30 天）K 线按长桥 → 盈透 → Yahoo 取，
  缓存 1 / 2 / 5 分钟；同时取报价的实时性（REALTIME / DELAYED / 未知，从不默认实时）。总时限 6 秒，超时就沿用存储的 K 线。
- `HintService`：只在「现在」时用实时 K 线（指定历史时点从不用）；日线、周线仍用已存数据。标记
  `MOMENTUM_LIVE_BARS:5m=longbridge,...`，并按报价标 `DELAYED_QUOTES` 或 `FEED_TYPE_UNKNOWN`。
- 长桥时间 bug：SDK 返回本机时区的无时区时间，适配器当成 UTC，日内 K 线晚 4 小时（本机 UTC+4），
  导致 15 分钟 / 1 小时线被判为有缺口（GAPPY）、个股页 1 小时 K 线时间错。已改为按本机时区解读（`VENDOR_NAIVE_LOCAL`），
  实测 NVDA 日内 K 线为 14:30–21:00 UTC；日线仍按交易日标签，不受影响。
- RockFlow 不接入：其 OAuth 令牌同时有下单权限，与「不连接真实下单功能」冲突（适配器保持未授权状态）。
- 实测 NVDA：动量来自长桥（5m / 15m / 1h），缺口和「缺 1 小时 RSI」消失；长桥报价实时性未知，已如实标出。

### H.9 全站中英文切换 ui-i18n-v1（2026-12-22 用户要求；IMPLEMENTED / TESTED，未验收）
- `web/src/i18n.tsx`：全局语言状态（默认中文，存在浏览器 localStorage `pqp.lang`）、`tr("中文", "English")`、`pick`、
  `useLang`、切换按钮 `LangToggle`（顶栏和登录页）。切换后页面重新加载数据，不需要刷新浏览器。
- 全部 24 个页面和公共组件（约 1000 处文字）改为中英两套；标记（`flags.ts`）、状态栏、徽章、提示条也随语言切换。
- 服务器数据里的固定中文（提示结论、分量名、原因、门槛、失效条件、因子名、行业名、技术分析说明、品种类型）：
  后端提示结果新增 `hint_label_en` / `label_en` / `reasons_en` / `blocked_by_en` / `invalidation_en`；前端在英文模式下
  用 `web/src/serverText.ts` 的固定对照表替换（只换完全匹配的词句和已知句式，新闻标题、代码、数字不动）。
- 已知限制：服务器返回的英文说明（如公式、数据源说明、部分页面的 note / disclaimer）在中文模式下仍是英文。
- 实测：中文模式下个股页、因子风险页全中文；英文模式下逐页扫描 24 个页面，除「中文」切换按钮外没有中文残留。
