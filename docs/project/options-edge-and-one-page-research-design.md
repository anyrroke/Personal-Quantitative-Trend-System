# 一页式个股研究 + 期权优势扫描：设计提案（待审批）

- **状态：APPROVED（用户 2026-12-20 回复"按设计开始做"）。** 第 8 节"不冲突的新文件"已实现（见第 11 节）；API / 前端接线仍待第 8 节归属决定。
- **性质：** 研究提示，供人工决策。不是投资建议，不下单，不连接交易接口。所有新信号固定标 `UNVERIFIED_SIGNAL`，直到用历史数据验证。
- **依赖：** `buy-sell-hint-and-symbol-search-design.md`（已批准的 A/B 节）。本文只补它没覆盖的部分。

---

## 0. 现有代码盘点（2026-12-19 检索结果）

| 能力 | 已有代码 | 状态 |
|---|---|---|
| 任意股票搜索 | `services/symbol_search.py` | 纯计算已写好、有测试；**没有 API、没有前端搜索框** |
| 买卖提示 | `intelligence/hint.py`（hint-v1） | 纯计算已写好、有测试；**没有接实时数据、没有 API、没有前端卡片** |
| 估值 | `valuation/dcf_engine/` | 引擎有；**实时模式没有输入**（自动 DCF 输入未批准） |
| BS 定价 / Greeks / 反解 IV | `options_intel/bs.py` | 可用 |
| ATM IV、期限结构、25Δ 偏斜、RV、IV/RV、IV Rank/百分位 | `options_intel/vol.py` | 可用；**个股 IV 历史只存在内存**，重启清零 → 个股 IV Rank 长期不可用（SPX/SPY 用 VIX 代替） |
| 认沽认购比、GEX、Gamma 翻转、Call/Put 墙、隐含波动幅度、财报波动 | `options_intel/positioning.py` | 可用 |
| 异常成交（成交量 ≥ 3×OI 且 ≥ 500 张） | `positioning.unusual_activity` | 可用，但**方向未知**（没有逐笔主动买卖数据） |
| 逐笔期权资金流（净权利金、主动买卖） | `positioning.flow` | 代码有，**没有数据源**（需 OPRA 逐笔） |
| 期权链 | Yahoo（运行时 LIVE）、Cboe 延迟链 `providers/cboe.py`（约 15 分钟延迟） | 只覆盖种子列表 24 只 |
| 新闻 | Yahoo News（LIVE）、Alpha Vantage / FMP 新闻（缺 Key 或额度）、Perplexity（付费，缺 Key） | 轮询式，分钟级 |
| SEC 公告 | `providers/sec_edgar.py` | 运行时未启用（`.env` 已有 `SEC_USER_AGENT`，只需加进 `PQP_DATA_SOURCES`） |
| Cboe VIX/VIX9D/VIX3M/VVIX/SKEW、全市场认沽认购比 | `providers/cboe_stats.py` + `vol_sentiment/` + 每日存档 | 可用，**未接进网页** |
| 单个合约 IV 是否"远高于平均" | — | **没有** |
| Sell Put 胜率 | — | **没有** |
| 深度虚值 Call 扫描 | — | **没有**（只有通用异常成交） |
| 卖空量 / 空头持仓 | — | **没有** |

---

## 1. 主线：搜任意股票 → 一页看全 → 买卖判断

一页（个股研究页）上依次显示，每块都标数据来源、时间、延迟：

1. 报价与 K 线、成交量（Yahoo；交叉验证 crosscheck 作为数据质量标记）
2. 估值高低（DCF；缺输入时显示"无估值"并说明原因）
3. 新闻（时间衰减打分，见 hint-v1 A.2）+ SEC 最新公告（8-K、Form 4 内部人交易）
4. 期权面板：IV30、IV/RV、IV Rank、期限结构、偏斜、认沽认购比、GEX、异常成交
5. **新增**：期权优势扫描（第 2–4 节）
6. **新增**：卖空量（FINRA，第 6 节）
7. 研究提示卡片（hint-v1），显示"未经回测验证，不是投资建议"

种子列表外的股票：首次打开时按需拉取（期权链用 Yahoo，Cboe 延迟链作备份），缓存 15 分钟；FMP 财报 24 小时一次（免费额度每天 250 次）。

---

## 2. 单个合约 IV 是否远高于平均

"平均"有四种口径，各算一个，页面一起显示：

| 口径 | 公式 | 现在能否算 |
|---|---|---|
| 同到期日微笑 | 合约 IV ÷ 同到期日、同 moneyness 的拟合 IV（相邻行权价插值）；偏离用该到期日残差的稳健 z 分数（中位数 / MAD） | 能 |
| 标的整体 | 合约 IV ÷ 标的 IV30（常数期限） | 能 |
| 实现波动 | 合约 IV ÷ RV20（标的近 20 日实现波动） | 能 |
| 自身历史 | 同 delta、同期限（如 30 天 25Δ Put）的 IV 在过去一年里的百分位 | **需要 IV 历史**：免费方案是每日存档（第 7 节），满一年才完整；立即可用需付费（ORATS / ThetaData） |

标记规则（参数 UNVALIDATED，以规则版本发布）：
- `IV_RICH`：微笑 z ≥ 2 **且** 合约 IV − 拟合 IV ≥ 5 个波动点
- `IV_RICH_VS_RV`：合约 IV ÷ RV20 ≥ 1.5
- 流动性过滤：OI ≥ 100、成交量 ≥ 10、买卖价差 ≤ 中间价的 10%；不满足时只显示、不标记（宽价差的 IV 不可信）
- 财报落在到期日之前：标 `EARNINGS_IN_WINDOW`（这时 IV 高是正常的，不是"便宜的权利金"）

---

## 3. Sell Put 胜率变大还是变小

**先说清楚一点：** 只用隐含波动率算出来的"胜率"（风险中性概率）与权利金是同一回事，本身不代表有优势。卖 Put 的优势来自"市场定价的波动（IV）高于之后真实发生的波动"。所以要同时算两种概率，比较两者的差。

对每个 Put（到期 7–60 天，流动性过滤同上）：

| 指标 | 公式 |
|---|---|
| 盈亏平衡价 | `BE = K − 权利金(中间价)` |
| 隐含胜率 P_IV | 到期时 `S_T > BE` 的概率，用合约 IV 按对数正态计算（`N(d2)`，K 换成 BE） |
| 实现波动胜率 P_RV | 同一公式，σ 换成预测实现波动（RV20 与 RV60 的均值，财报在窗口内时加上历史财报跳空） |
| **胜率优势** | `ΔP = P_RV − P_IV`；> 0 表示按真实波动看，胜率比权利金暗示的高 |
| 期望收益（按 RV 测度） | 每张合约的期望盈亏 ÷ 占用保证金（现金担保：K×100） |
| 年化收益 | 权利金 ÷ (K − 权利金) × 365 / 天数 |

结论档位：`ΔP ≥ +3%` 且期望收益 > 0 → **胜率增大**；`ΔP ≤ −3%` → **胜率缩小**；之间为"中性"。下列情况强制降为"不判断"：财报在窗口内但没有历史财报跳空数据、流动性不达标、IV 缺失。

验证（批准后另做）：
- 价格部分：用免费日线做历史回放（假设 IV = 当时的 VIX 或 IV30 代理），检验 ΔP 的方向是否预测实际胜率。
- 完整验证需要历史期权链：ThetaData 免费层（约 2023-06 起 EOD）可以做，有限；完整十年需付费。

---

## 4. 个股 / 大盘的深度虚值 Call

定义（满足任一即可）：Call 的 delta ≤ 0.10，或行权价 ≥ 现价 × (1 + 2σ√T)（σ = ATM IV）。

扫描范围：个股 = 搜到的那一只；大盘 = SPX、SPY、QQQ、IWM、DIA、VIX，外加种子列表。

每个合约显示：行权价、到期、delta、虚值幅度 %、成交量、OI、成交量 / OI、权利金总额（成交量 × 中间价 × 100）、IV 相对微笑。

标记：
- `DEEP_OTM_CALL_SPECULATION`：成交量 / OI ≥ 3、成交量 ≥ 500、权利金总额 ≥ 5 万美元
- `DEEP_OTM_CALL_OVERPRICED`：微笑 z ≥ 2（适合卖出方研究）
- 一律附 `FLOW_DIRECTION_UNCERTAIN`：没有逐笔数据时，无法区分是买方开仓还是卖方开仓

---

## 5. 市场第一消息 / 第一时间期权动量

| 目标 | 免费能做到的 | 付费才能做到的 |
|---|---|---|
| 公司公告 | SEC EDGAR 最新公告 feed（8-K、Form 4、13D/G），每 60 秒轮询一次（SEC 限每秒 10 次请求），延迟约 1–2 分钟 | — |
| 新闻稿 | PR Newswire、GlobeNewswire、Business Wire 的 RSS，每 60 秒轮询一次，延迟约分钟级 | Benzinga 实时新闻（通过 Massive 每月 $99） |
| 新闻聚合 | Yahoo News、Finnhub 公司新闻（免费 Key），分钟级 | 秒级的突发新闻（Benzinga Pro 等） |
| 期权动量 | 15 分钟延迟链（Yahoo / Cboe）每 5 分钟拍一次快照，相邻快照的成交量差 → 近似资金流（无主动买卖方向） | 实时逐笔（OPRA）：Massive Options Advanced、Unusual Whales、IBKR OPRA 报价 |

"第一时间"的结论：**免费源只能做到分钟级加 15 分钟延迟的期权数据**；要秒级的期权逐笔和突发新闻必须付费。最便宜的实时期权报价是 IBKR（IB Gateway 已安装），但它按合约订阅（默认 100 条行情线），只能盯少量合约，不能扫全链。

---

## 6. 多头 / 空头量

| 数据 | 来源 | 费用 |
|---|---|---|
| 每日卖空成交量、卖空占比 | FINRA Reg SHO 每日文件（`CNMSshvolYYYYMMDD.txt`），无 Key | 免费 |
| 空头持仓（每月两次） | FINRA Equity Short Interest | 免费 |
| 借券费率、可借数量 | IBKR（有账户即可） | 免费（需账户） |
| 主动买入 / 主动卖出成交量（逐笔方向） | 需要逐笔成交和报价 | 付费（Massive Stocks、Databento 等） |

---

## 7. 每日 IV 存档（让 IV Rank 和第 2 节"自身历史"口径变得可用）

与 Cboe 每日存档同一套机制（launchd、目录在 `~/Library/Application Support/`）：每个交易日收盘后，对种子列表和最近搜索过的股票记录 IV30、25Δ Put / Call IV、ATM IV、RV20，写入 CSV。满 20 个交易日开始给出百分位，满 252 个交易日完整。之后与"数据库版本"一起迁移进 PostgreSQL。

---

## 8. 实现分工（需要决定）

- **新文件、不和任何会话冲突**：`src/pqp/options_edge/`（`iv_rich.py`、`sell_put.py`、`deep_otm.py`，纯计算，依赖 `options_intel.bs` 和 `contracts`）、`providers/finra_short.py`、`providers/sec_latest.py`、`providers/press_wire_rss.py`、IV 每日存档脚本。**本会话可以直接做。**
- **要改其他会话正在改的文件**：API 路由、`runtime/data_sources.py`、`services/`、`web/` 页面。归属仍待决定（hint 设计 C.4）。
- `options_intel/` 归 IntelliJ 会话：本设计只读取它，不修改它。

## 9. 需要你决定的事项

1. 第 2–4 节的口径和阈值是否同意（之后都以规则版本发布，可以再调）。
2. 第 3 节"两种概率之差"的定义是否同意。
3. 是否先做第 7 节的 IV 每日存档（越早开始，IV Rank 越早可用）。
4. 第 8 节：接线（API、前端）由哪个会话做。
5. 是否购买付费源，以及先买哪一个（见第 10 节）。

## 10. 数据源费用（2026-12 查询；价格以官网为准）

### 10.1 需要付费

| 用途 | 数据源 | 价格 | 说明 |
|---|---|---|---|
| 实时期权报价（少量合约） | IBKR OPRA Top of Book | 每月 $1.50（非专业；当月佣金 ≥ $20 免收） | 最便宜；IB Gateway 已装；按合约订阅，扫不了全链 |
| 实时期权逐笔 / 全链快照 | Massive Options Advanced | 每月 $199 | Starter $29 / Developer $79 都是 15 分钟延迟；个人许可 |
| 期权资金流 / 异常单 / 暗池 | Unusual Whales API | 每月 $99（期权入门）至 $375（含 WebSocket） | 没有免费层，7 天试用；仅限个人使用 |
| 历史 IV / IV Rank / 历史期权链 | ORATS Data API | 每月 $199（延迟）/ $299（实时） | `orats.py` 已写好，缺 Token |
| 实时新闻 | Benzinga（通过 Massive） | 每月 $99 | 仅限个人使用 |
| 网页实时搜索新闻 | Perplexity Search API | 按次计费 | 适配器已写好，缺 Key |
| 主动买卖逐笔（股票） | Massive Stocks / Databento | 按套餐 | 第 6 节最后一行 |

### 10.2 暂时不需要付费

| 用途 | 数据源 | 限制 |
|---|---|---|
| 日线 / 分钟线 / 成交量 | Yahoo（已接入） | 非官方、延迟 |
| 价格交叉验证 | Alpha Vantage、FMP（已有 Key）；Tradier、Twelve Data、Finnhub、Alpaca、Tiingo（免费 Key 待申请） | 各有每日额度 |
| 期权链（IV、Greeks、OI、成交量） | Yahoo（已接入）、Cboe 延迟链 | 约 15 分钟延迟 |
| 波动率指数、全市场认沽认购比 | Cboe CSV / 每日统计（已接入并每日存档） | 收盘后 |
| 历史期权链（验证用） | ThetaData 免费层 | 约 2023-06 起 EOD |
| 公司公告 | SEC EDGAR（`.env` 已有 User-Agent） | 每秒 10 次 |
| 新闻 | Yahoo News（已接入）、Finnhub 公司新闻（免费 Key）、新闻稿 RSS | 分钟级 |
| 卖空量 / 空头持仓 | FINRA Reg SHO 日文件、Short Interest | 每日 / 每半月 |
| 财报 / 估值输入 | FMP（每天 250 次）、SEC companyfacts | 额度 |
| 利率 / 宏观 | FRED（已有 Key）、Treasury、BLS | — |
| 实时期权报价 | Tradier（开户获批后，生产 Token） | 需开户审核；是否免费实时需开户后确认 |

---

## 11. 实现记录（2026-12-20）

| 项目 | 文件 | 验证 |
|---|---|---|
| IV 偏高 / Sell Put / 深度虚值 Call（`edge-v1`） | `src/pqp/options_edge/`（`common`、`iv_rich`、`sell_put`、`deep_otm`、`report`） | 合成链单元测试 15 项；NVDA、SPY 真实数据运行 |
| FINRA 卖空量 + 空头持仓 | `providers/finra_short.py` | 单元测试；真实接口 LIVE（无 Key） |
| SEC 最新公告 | `providers/sec_latest.py` + `news/feed_xml.py`（拒绝 DOCTYPE / ENTITY） | 单元测试；真实接口 LIVE_VERIFIED |
| PR Newswire 新闻稿 | `providers/press_wire_rss.py` | 单元测试；真实接口 LIVE |
| 实时输入编排 | `src/pqp/market_data/edge_live.py`（Yahoo 链、FRED DTB3、财报日、FINRA、SEC、PRN） | 真实运行 |
| 一页式命令行预览 | `scripts/stock_page.py SYMBOL [--json] [--iv-archive data/iv]` | 真实运行 |
| IV 每日存档 | `scripts/iv_daily_archive.py`；`cboe_archive_sync.sh` 同步、launchd 同一任务；仓库 `data/iv` 链到副本 | 副本运行 18/18 |

与设计的差异（保守方向）：
1. **价内合约不标 IV_RICH**（只显示 z 分数）：价内期权主要是内在价值，一分钱报价噪声就让 IV 大幅跳动。
2. **深度虚值 Call 默认排除 0–6 天到期**：两天到期、虚值 1% 的 Call 的 delta 就低于 0.10，但不符合"深度虚值"的一般含义（`min_days=0` 可看）。
3. **财报日**：FMP 免费版的 earnings-calendar 返回 HTTP 402（不在套餐内），改用 Yahoo 财报日期（非官方）作为备选；典型财报波动 = 过去各次财报日及次日收盘涨跌幅绝对值的较大者，取中位数。
4. GlobeNewswire RSS 对程序返回 403（未绕过），Business Wire 首页 RSS 已停用；新闻稿只接 PR Newswire。
5. FINRA 日卖空量只覆盖 FINRA 设施（场外）成交量，结果标 `FINRA_FACILITIES_ONLY`。

### 11.1 网页接入（2026-12-20，已完成）

| 项目 | 文件 | 验证 |
|---|---|---|
| 服务层：10 分钟缓存（最多 50 个代码）、同一代码并发请求共用一次取数、每块单独报错 | `src/pqp/services/edge.py`（`EdgeService.page`） | `tests/unit/stock_page/test_stock_page.py` 7 项 |
| 接口 `GET /api/v1/stock-page/{symbol}?refresh=` | `src/pqp/api/routers/edge.py`；`app.py`、`services/container.py` 只做追加 | 接口测试 + OpenAPI 快照已重新生成 |
| 网页 `#/stock/<ref>`：顶栏搜索直达；页面依次是买卖研究提示、波动率概况、IV 偏高、Sell Put 胜率、深度虚值 Call（按成交额排序 + 定价偏贵）、FINRA 多空、SEC/PRN 消息 | `web/src/pages/StockPage.tsx`、`web/src/api/stockPage.ts`；`SymbolSearch` 新增 `target` 参数；`App.tsx` 只做追加 | `web/tests/stockPage.test.tsx`；tsc、vitest 188 项、vite build |
| 首次取数约 10–60 秒，超过 API 统一的 10 秒请求上限 | 服务最多等 7 秒，没完成就返回 `STOCK_PAGE_COLLECTING`，后台继续取数；网页每 3 秒自动重试 | 本地 8791 实测：AAPL 第 3 次请求拿到结果；NVDA、PLTR 在浏览器中完整显示 |

全量单测 2768 项通过。IV30 百分位要等每日 IV 存档满 20 个交易日才会显示。

## 12. 按代码搜索股票与衍生品（2026-12-20，已完成）

### 12.1 改之前的覆盖范围（本地实测）

| 类别 | 例子 | 改之前 |
|---|---|---|
| 普通股（含 OTC、ADR） | AAPL、BRK.B、BABA、TSM | 可以：SEC company_tickers.json，共 10,331 个（Nasdaq 4,331、NYSE 3,227、OTC 2,565） |
| 信托型 ETF | SPY、QQQ、IWM、GLD、IBIT | 可以 |
| 基金系列 ETF | VOO、TQQQ、XLF、TLT | **不行**：它们只在 company_tickers_mf.json 里 |
| 指数 | ^VIX、^SPX、^TNX | **不行**：只有监控列表里的 SPX/NDX/DJI，而且一页通会把 SPX 当股票去取，返回 404 |
| 期货 | ES=F、CL=F、ESH27 | **不行** |
| 单个期权合约 | NVDA261231C00150000 | **不行** |

### 12.2 现在

* `GET /api/v1/search/codes?q=` 先把输入解析成候选代码，再用 Yahoo 的 quoteType 校验（命中缓存 24 小时，未找到缓存 1 小时，最多等 6 秒）：
  * 期权：OCC 代码，或 `NVDA 2026-12-31 150 C` 这种写法
  * 指数：`^XXX`，或 VIX / SPX / DXY 等常用简称
  * 期货：`ES=F`、常用品种代码 `ES`/`CL`/`GC`，或带月份的 `ESH27`
  * 加密货币：`BTC-USD`
  * 其他股票/ETF 代码
* 行情源确认不存在的代码不显示；行情源不可用时，已解析出的衍生品仍显示，但标"未确认"。
* `GET /api/v1/instrument-quote?ref=`：期权、期货、指数、加密货币的详情页（`#/instrument/<ref>`）。显示行情、1 年统计（RV20/RV60、52 周区间）和近 60 日走势。期权合约另外显示：Greeks、它在同到期日 IV 曲线上的位置、认沽的 Sell Put 胜率、认购的深度虚值判断。
* SEC 代码表合并了 company_tickers_mf.json（28,689 个基金份额代码），VOO/TQQQ/XLF 能搜到，买卖提示也能用（ETF 没有基本面，提示通常显示"数据不足"）。
* 一页通支持指数代码（`^SPX`），用来分析指数期权；FINRA 和 SEC 两块对指数不适用，直接跳过。
* 顶栏搜索把两种结果合在一起：衍生品排最前，每行带类型标签。

### 12.3 发现并修掉的数据问题

Yahoo 对没有买卖报价的合约（收盘后、周末，指数期权尤其常见）仍然给出 IV，但那是求解器的占位数（0.0625、0.03125 … 1e-5）。2026-12-20 实测：^SPX 一半以上的合约都是这种情况，算出来的结果是"+2% 虚值的 Call delta 为 0.000、疑似投机买入 15 个"，这是错的。
`options_edge/quotes.py` 现在会在分析前舍弃这类合约的 IV 和 Greeks；超过一半合约没有报价时，标 `QUOTES_MISSING_MOST_CHAIN`，页面显示红色提示。NVDA 这类有报价的个股不受影响（只去掉了 279 个远端合约）。
