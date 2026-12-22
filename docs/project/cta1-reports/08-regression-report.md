# CTA-1 回归测试报告（Regression Report）

- 状态: IMPLEMENTED / TESTED / PENDING REVIEW
- 日期: 2026-12-22；全部在本机运行，不连数据库、不连券商（单元测试用内存数据和假取数器）

## 1. 命令和结果

| 命令 | 结果 |
|---|---|
| `uv run --offline pytest -q tests/unit` | **2963 passed，0 failed**（之后又加 1 项 CTA 依赖边界测试，CTA 目录 49 passed） |
| `uv run --offline pytest -q tests/unit/cta` | 49 passed |
| `uv run --offline mypy src/pqp` | 363 个文件无问题 |
| `uv run --offline ruff check src tests` | 1 项：`tests/unit/p2/test_macro_pit.py:18` 行长，**原有问题**，本次未改 |
| `cd web && npx tsc --noEmit -p .` | 通过 |
| `cd web && npx vitest run` | **16 个文件 230 passed** |
| `npx prettier --check`（本次修改的前端文件） | 通过 |

## 2. CTA 测试覆盖（`tests/unit/cta/`）

| 类别 | 例子 |
|---|---|
| 单元 | 动量手算核对、均线排列、唐奇安只用前 N 日、ATR 过滤、波动下限和上限、ADX、状态规则、配置哈希 |
| 无未来数据 | 改掉未来 K 线后过去的信号、状态、净值完全不变；次日开盘成交 |
| 回测正确性 | 跳空止损按开盘价、盘中止损、成本、借券费、买入持有、SMA 规则、各模式输出一致、总 / 净敞口上限 |
| 走步 / 参数稳定性 | 窗口不重叠、结果可复现、参数小变化结果平滑、缓存不混用模式 |
| 数据缺失 | 缺日内周期、历史太短（PARTIAL）、复权因子缺失、取数失败只影响该股票 |
| 多周期对齐 | 4h / 30m 合成锚点、盘前盘后最多削弱 10% |
| 组合风险 | 板块、单票、热度、回撤越限，空组合 |
| 服务 / 接口 | 缓存、首次取数中、筛选排序、观察池来自配置、401 / 422 / 400 / 200 |
| 分层 | 引擎只被服务层组合；`strategies/cta` 只依赖标准库和纯计算模块 |
| 前端 | 导航、12 个板块、筛选请求参数、指数范围、解释、组合、回测、对比、失败股票、英文 |

## 3. 已有功能

- 全量 2963 项单元测试和 230 项前端测试都通过，没有改动或删除已有模块的功能。
- 修改的已有文件只有：`api/app.py`（注册路由）、`services/container.py`（加 CTA 服务）、`web/src/App.tsx`（导航）、`web/src/flags.ts`（新标记的中英文）、`web/src/styles.css`（新样式）、`tests/unit/phase9/test_layering.py`（把 strategies 加进引擎包列表）、`tests/unit/phase9/openapi_snapshot.json`（只增加 CTA 接口）。
