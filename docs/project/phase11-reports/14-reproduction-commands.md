# 独立审查所需的复现命令

- 状态: PENDING INDEPENDENT REVIEW
- 全部在项目根目录 `~/Downloads/PersonalQuantPlatform` 运行；不需要数据库、不需要券商、不需要 API Key（单元测试全部离线）

## 1. 后端

```bash
uv run --offline pytest -q tests/unit/portfolio_risk          # Phase 11：75 项
uv run --offline pytest -q                                     # 全量回归
uv run --offline mypy src/pqp tests/unit/portfolio_risk        # 类型检查
uv run --offline ruff check src tests/unit/portfolio_risk      # 代码规范
```

单项：

```bash
uv run --offline pytest -q tests/unit/portfolio_risk/test_math_validation.py   # 手算核对
uv run --offline pytest -q tests/unit/portfolio_risk/test_coordination.py -k scenario   # 情景 A–I
uv run --offline pytest -q tests/unit/portfolio_risk/test_architecture.py      # 分层和安全边界
```

## 2. 前端

```bash
cd web && npx vitest run tests/portfolioRisk.test.tsx
cd web && npx vitest run
cd web && npx tsc --noEmit -p .
```

## 3. 本机浏览器复现（需要网络取 Yahoo 延迟行情）

1. 按 README"如何登录"一节启动本机平台并登录。
2. 打开 `#/portfolio-risk/model-ai-tech`：逐个查看 13 个标签；在"What-if"标签输入调整。
3. 打开 `#/coordination/model-ai-tech%2FNVDA`：查看 NVDA 详情和建议，点"按建议模拟"。
4. 服务刚启动时第一次打开可能显示"正在拉取"，页面会自动刷新。

## 4. 合成数据性能复现

`tests/unit/portfolio_risk/synthetic.py` 用固定种子生成行情；性能数值来自同一生成器（40 个资产 × 1260 个交易日），在 Python 里调用 `engine.build`、`whatif.simulate`、`optimize.solve` 计时即可复现。

## 5. 交付时的结果（2026-12-23）

| 命令 | 结果 |
|---|---|
| `uv run --offline pytest -q tests/unit` | **3039 passed，0 failed**（开发前 2963 + CTA 1；新增 Phase 11 75 项，含 2026-12-23 回撤提醒线测试） |
| `uv run --offline pytest -q tests/unit/portfolio_risk` | 75 passed |
| `uv run --offline mypy src/pqp` | 392 个文件无问题 |
| `uv run --offline ruff check src tests` | 1 项：`tests/unit/p2/test_macro_pit.py:18` 行长，**原有问题**，本次未改 |
| `cd web && npx vitest run` | 17 个文件 245 passed |
| `cd web && npx tsc --noEmit -p .` | 通过 |
| `npx prettier --check`（本次新增 / 修改的前端文件） | 通过 |
| `uv run --offline pytest -q`（含 `tests/integration`、`tests/phase10`） | 21 failed、69 errors，**都与本阶段无关**：本机 PostgreSQL `initdb` 失败（phase10 启动 / 持久化测试），以及种子导入测试仍期望 24 个代码而已提交的种子文件现有 33 个（`tests/integration/test_seed_import.py`、`test_cli_registry.py`）。这些测试不涉及本阶段的任何文件；本阶段没有修改种子、数据库或启动脚本 |
