# 初始监控标的清单（v2，已审核通过）

状态：**2026-11-07 审核通过**，由 `mdata seed config/watchlist.seed.yaml` 导入 Instrument Registry。本文档与 YAML 由同一定义生成，二者一致。

图例：✅ 已用真实 API 验证 · ⚠️ 未验证（按供应商文档格式，未实测） · ❓ 未知（代码或覆盖情况须实测确认） · n/a 不适用

yfinance 验证：2026-11-07，yfinance 1.8.0 `Ticker.info`，核对 quoteType / exchange / currency。

## 分类汇总

| 资产类型 | 数量 | 标的 | 可交易 | 公司财务报表 |
|---|---|---|---|---|
| STOCK | 13 | MU, NVDA, AMD, MRVL, WDC, MRNA, BRK.B, AAPL, MSFT, GOOGL, AMZN, META, TSLA | 是 | 有 |
| ETF | 5 | SMH, SPY, QQQ, DIA, IWM | 是 | 无 |
| INDEX | 6 | SPX, NDX, COMP, DJI, RUT, SOX | 否 | 无 |
| 合计 | 24 | | | |

## 完整清单

| # | Symbol | 名称 | 类型 | 交易所 | 币种 | Longbridge | yfinance | FMP | Alpha Vantage | IBKR | SEC CIK | 关联 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | **MU** | Micron Technology, Inc. | STOCK | XNAS | USD | `MU.US` ⚠️ | `MU` ✅ | `MU` ⚠️ | `MU` ⚠️ | `MU` ⚠️ | `0000723125` ⚠️ | — |
| 2 | **NVDA** | NVIDIA Corporation | STOCK | XNAS | USD | `NVDA.US` ⚠️ | `NVDA` ✅ | `NVDA` ⚠️ | `NVDA` ⚠️ | `NVDA` ⚠️ | `0001045810` ⚠️ | — |
| 3 | **AMD** | Advanced Micro Devices, Inc. | STOCK | XNAS | USD | `AMD.US` ⚠️ | `AMD` ✅ | `AMD` ⚠️ | `AMD` ⚠️ | `AMD` ⚠️ | `0000002488` ⚠️ | — |
| 4 | **MRVL** | Marvell Technology, Inc. | STOCK | XNAS | USD | `MRVL.US` ⚠️ | `MRVL` ✅ | `MRVL` ⚠️ | `MRVL` ⚠️ | `MRVL` ⚠️ | `0001835632` ⚠️ | — |
| 5 | **WDC** | Western Digital Corporation | STOCK | XNAS | USD | `WDC.US` ⚠️ | `WDC` ✅ | `WDC` ⚠️ | `WDC` ⚠️ | `WDC` ⚠️ | `0000106040` ⚠️ | — |
| 6 | **MRNA** | Moderna, Inc. | STOCK | XNAS | USD | `MRNA.US` ⚠️ | `MRNA` ✅ | `MRNA` ⚠️ | `MRNA` ⚠️ | `MRNA` ⚠️ | `0001682852` ⚠️ | — |
| 7 | **BRK.B** | Berkshire Hathaway Inc. (Class B) | STOCK | XNYS | USD | `BRK.B.US` ⚠️ | `BRK-B` ✅ | `BRK-B` ⚠️ | `BRK-B` ⚠️ | `BRK B` ⚠️ | `0001067983` ⚠️ | — |
| 8 | **AAPL** | Apple Inc. | STOCK | XNAS | USD | `AAPL.US` ⚠️ | `AAPL` ✅ | `AAPL` ⚠️ | `AAPL` ⚠️ | `AAPL` ⚠️ | `0000320193` ⚠️ | — |
| 9 | **MSFT** | Microsoft Corporation | STOCK | XNAS | USD | `MSFT.US` ⚠️ | `MSFT` ✅ | `MSFT` ⚠️ | `MSFT` ⚠️ | `MSFT` ⚠️ | `0000789019` ⚠️ | — |
| 10 | **GOOGL** | Alphabet Inc. (Class A) | STOCK | XNAS | USD | `GOOGL.US` ⚠️ | `GOOGL` ✅ | `GOOGL` ⚠️ | `GOOGL` ⚠️ | `GOOGL` ⚠️ | `0001652044` ⚠️ | — |
| 11 | **AMZN** | Amazon.com, Inc. | STOCK | XNAS | USD | `AMZN.US` ⚠️ | `AMZN` ✅ | `AMZN` ⚠️ | `AMZN` ⚠️ | `AMZN` ⚠️ | `0001018724` ⚠️ | — |
| 12 | **META** | Meta Platforms, Inc. | STOCK | XNAS | USD | `META.US` ⚠️ | `META` ✅ | `META` ⚠️ | `META` ⚠️ | `META` ⚠️ | `0001326801` ⚠️ | — |
| 13 | **TSLA** | Tesla, Inc. | STOCK | XNAS | USD | `TSLA.US` ⚠️ | `TSLA` ✅ | `TSLA` ⚠️ | `TSLA` ⚠️ | `TSLA` ⚠️ | `0001318605` ⚠️ | — |
| 14 | **SPX** | S&P 500 | INDEX | —（S&P Dow Jones Indices 计算） | USD | `.SPX.US` ❓ | `^GSPC` ✅ | `^GSPC` ⚠️ | — ❓ | `SPX` IND/CBOE ⚠️ | n/a | — |
| 15 | **NDX** | Nasdaq-100 | INDEX | —（Nasdaq 计算） | USD | `.NDX.US` ❓ | `^NDX` ✅ | `^NDX` ⚠️ | — ❓ | `NDX` IND/NASDAQ ⚠️ | n/a | — |
| 16 | **COMP** | Nasdaq Composite | INDEX | —（Nasdaq 计算） | USD | `.IXIC.US` ❓ | `^IXIC` ✅ | `^IXIC` ⚠️ | — ❓ | `COMP` IND/NASDAQ ⚠️ | n/a | — |
| 17 | **DJI** | Dow Jones Industrial Average | INDEX | —（S&P Dow Jones Indices 计算） | USD | `.DJI.US` ❓ | `^DJI` ✅ | `^DJI` ⚠️ | — ❓ | `INDU` IND/CME ⚠️ | n/a | — |
| 18 | **RUT** | Russell 2000 | INDEX | —（FTSE Russell 计算） | USD | `.RUT.US` ❓ | `^RUT` ✅ | `^RUT` ⚠️ | — ❓ | `RUT` IND/RUSSELL ⚠️ | n/a | — |
| 19 | **SOX** | PHLX Semiconductor Index | INDEX | —（Nasdaq 计算） | USD | `.SOX.US` ❓ | `^SOX` ✅ | `^SOX` ⚠️ | — ❓ | `SOX` IND/NASDAQ ⚠️ | n/a | — |
| 20 | **SMH** | VanEck Semiconductor ETF | ETF | XNAS | USD | `SMH.US` ⚠️ | `SMH` ✅ | `SMH` ⚠️ | `SMH` ⚠️ | `SMH` ⚠️ | n/a | — |
| 21 | **SPY** | SPDR S&P 500 ETF Trust | ETF | ARCX | USD | `SPY.US` ⚠️ | `SPY` ✅ | `SPY` ⚠️ | `SPY` ⚠️ | `SPY` ⚠️ | n/a | TRACKS → SPX |
| 22 | **QQQ** | Invesco QQQ Trust | ETF | XNAS | USD | `QQQ.US` ⚠️ | `QQQ` ✅ | `QQQ` ⚠️ | `QQQ` ⚠️ | `QQQ` ⚠️ | n/a | TRACKS → NDX |
| 23 | **DIA** | SPDR Dow Jones Industrial Average ETF Trust | ETF | ARCX | USD | `DIA.US` ⚠️ | `DIA` ✅ | `DIA` ⚠️ | `DIA` ⚠️ | `DIA` ⚠️ | n/a | TRACKS → DJI |
| 24 | **IWM** | iShares Russell 2000 ETF | ETF | ARCX | USD | `IWM.US` ⚠️ | `IWM` ✅ | `IWM` ⚠️ | `IWM` ⚠️ | `IWM` ⚠️ | n/a | TRACKS → RUT |

## 说明

- **指数 ≠ ETF**：SPX/NDX/COMP/DJI/RUT/SOX 是指数（INDEX），只是计算值，不能直接交易、没有成交量意义上的流动性、没有公司财务报表、没有 PE/EPS（yfinance 对 6 个指数返回的 trailingPE / trailingEps 均为空）。SPY/QQQ/DIA/IWM/SMH 是可交易的 ETF，与指数通过 `tracks` 关联。
- 指数的 `currency = USD` 表示计价参考，数值单位是**指数点**（`value_unit: index_points`），不是每股价格。
- ETF 有净值、持仓、费率等基金属性，但没有经营公司财务报表；估值类指标（如成分股加权 PE）需由成分股数据计算，不能假设供应商提供。
- 指数的规范代码（canonical symbol）采用 SPX / NDX / COMP / DJI / RUT / SOX；各供应商代码只存在于映射表中。
- Longbridge 指数代码均为推测格式（`.XXX.US`），标记为 ❓，必须在 Longbridge 接口开发阶段实测；也可能 Longbridge 不提供某些指数。
- Alpha Vantage 对指数的覆盖情况未知，映射留空（❓）。
- SEC CIK 作为发行人级标识存入 `ref.instrument_identifiers`（不是供应商代码映射）；未验证：SEC 要求请求带联系邮箱的 User-Agent，`SEC_USER_AGENT` 尚未配置。
- ETF→指数关联（`ref.instrument_relations`，类型 TRACKS）：SPY→SPX、QQQ→NDX、DIA→DJI、IWM→RUT。SMH 跟踪的 MVIS US Listed Semiconductor 25 Index 不在清单中，只记录名称，不关联到 SOX。
