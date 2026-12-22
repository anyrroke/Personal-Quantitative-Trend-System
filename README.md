# 个人量化研究平台（Personal Quantitative Platform，PQP）

一个在自己电脑上运行的**美股研究终端**：把行情、财报、估值、期权、新闻、宏观等数据汇总到一个网页里，用固定、可追溯的规则给出研究提示。

> **只做研究，不做交易。** 平台不会下单，也不连接任何券商的交易功能。所有提示都是"研究信号"，没有经过回测验证，不构成投资建议。

## 它能做什么

| 菜单 | 用途 |
|---|---|
| 市场总览 / 市场情绪 | 大盘、VIX、板块 ETF、市场情绪和风险等级 |
| 监控列表 | 自己关注的股票、ETF |
| 个股研究 / 个股一页通 | 输入股票代码，在一页里看 K 线（日线、1 小时）、估值、期权、新闻等 |
| 买卖提示 | 综合动量、估值、情绪等，给出"偏多 / 中性 / 偏空"研究提示，每一项都能看到依据 |
| 估值 | 用 DCF 现金流折现、华尔街分析师目标价、远期市盈率等多种方法估值，取中位数，并标明数据来源 |
| 技术分析 / 回测 | 技术指标和策略回测 |
| CTA 趋势 | 趋势跟踪模型：动量、均线、唐奇安突破、波动调整趋势、多周期五类信号合成 0–100 的趋势分，给出市场状态、模拟仓位、组合风险，并能用真实历史数据回测、和买入持有对比（观察池在 `config/cta_universe.yaml`，可在页面上输入其他股票） |
| 组合与风险 / 因子风险 | 组合风险和因子暴露（ETF 因子模型、PCA 统计模型） |
| 期权 / 期权情报 | 期权链、隐含波动率、市场期权情绪 |
| 期权情报 → 深度虚值扫描器 | 按真实 Delta 把期权分成平值、虚值、深度虚值、很深虚值、极深虚值；扫描大额和异常成交；给出买方最大损失、盈亏平衡价等风险 |
| 实时行情 / 新闻 / 新闻前异动 | 延迟或实时行情、新闻，以及新闻发布前的价格异动 |
| 公司财报 / SEC 文件 | 来自 SEC 的财务数据和公告 |
| 宏观 / 预测市场 | FRED 等官方宏观数据、预测市场概率 |
| 数据采集 / 数据源监控 / 数据质量 | 每个数据源是否在线、数据是否新鲜、有哪些缺失 |

整个平台遵循几个原则：

- **数据缺失就直接说缺失**，不会用估算或编造的数字代替。每个结果都带状态（正常 / 部分数据 / 数据不足），以及用中文说明的提示标签。
- **每个数字都能追溯**：来自哪个数据源、什么时间取得、用的是哪个版本的算法。
- **界面可以在中文和英文之间切换**（右上角按钮）。

## 数据来源

平台只使用你在 `PQP_DATA_SOURCES` 里明确列出的数据源，默认一个都不开。

| 名称 | 内容 | 需要什么 |
|---|---|---|
| `yahoo` | 行情、K 线、期权链、分析师预期 | 不需要 Key |
| `yahoo_news` | 新闻 | 不需要 Key |
| `cboe` | 期权链（约 15 分钟延迟，含数据商提供的 Greeks） | 不需要 Key |
| `sec_edgar` | 财报、公告 | 在 `.env` 里设置 `SEC_USER_AGENT`（你的名字和联系邮箱，SEC 要求） |
| `fred` | 美国宏观数据 | `FRED_API_KEY`（可免费申请） |
| `fmp` | 公司资料、Beta | `FMP_API_KEY` |
| `longbridge` | 长桥行情 | 长桥 OpenAPI 的 Key |
| `ibkr` | 盈透行情（只读） | 自己在本机登录 IB Gateway |
| `kalshi` | 预测市场 | 不需要 Key |
| `alphavantage_market` | 只用于核对 SEC 的财务数字 | `ALPHAVANTAGE_API_KEY` |

## 安装

需要准备：
- macOS 或 Linux
- Python 3.11 和 [uv](https://docs.astral.sh/uv/)
- Node.js（用来构建网页）
- PostgreSQL（本机模式会自动建一个独立的数据库实例）

也可以用 Docker 运行，见 `deploy/`。

```bash
git clone https://github.com/anyrroke/Personal-Quantitative-Trend-System.git
cd Personal-Quantitative-Trend-System
uv sync --all-extras          # 安装 Python 依赖
cd web && npm ci && cd ..     # 安装网页依赖
cp .env.example .env          # 在 .env 里填你自己的 API Key（这个文件不会被提交）
```

## 使用

**1. 选一个数据目录**，例如 `~/pqp-home`。数据库和日志都放在这个目录里，不会动到别的地方。

**2. 在数据目录里写运行设置文件** `~/pqp-home/pqp.env`。这里只放开关，不要放 Key；放了 Key 平台会拒绝启动。

```bash
PQP_DATA_SOURCES=yahoo,yahoo_news,cboe,sec_edgar,fred,fmp
PQP_HINT_USE_VALUATION=1
```

**3. 第一次运行**：这一步会建数据库，并创建管理员账号。密码由你在终端里输入，至少 12 位。

```bash
PQP_HOME=~/pqp-home ./scripts/pqp-first-run.sh --username 你的用户名
```

**4. 以后每次启动**：会自动打开浏览器，地址是 `http://127.0.0.1:8000`。

```bash
PQP_HOME=~/pqp-home ./scripts/pqp-up.sh
```

**5. 登录平台**

1. 启动后用浏览器打开 `http://127.0.0.1:8000`，会自动进入登录页。
2. 输入**第 3 步创建的管理员用户名和密码**，点"登录"。
3. 登录后左侧是菜单；右上角可以切换中文 / 英文，"退出登录"按钮也在右上角。

账号管理（在终端里运行，密码在终端里输入两次，不会显示，也不会保存到任何文件）：

```bash
# 新建账号（至少 12 位密码）；加 --read-only 就是只读账号
PQP_HOME=~/pqp-home ./scripts/pqp-user.sh create --username 新用户名
# 查看所有账号
PQP_HOME=~/pqp-home ./scripts/pqp-user.sh list
# 停用 / 恢复某个账号
PQP_HOME=~/pqp-home ./scripts/pqp-user.sh disable --username 用户名
PQP_HOME=~/pqp-home ./scripts/pqp-user.sh enable --username 用户名
```

登录常见问题：

- **打不开页面**：先运行 `PQP_HOME=~/pqp-home ./scripts/pqp-status.sh`，看平台是否在运行；没运行就执行第 4 步的启动命令。
- **密码连续输错**：15 分钟内连续输错 5 次会被暂时拒绝登录，等 15 分钟再试。
- **忘记密码**：目前没有"重置密码"命令。用另一个管理员账号或终端新建一个账号，再把旧账号停用。
- **多久要重新登录**：登录后最长保持 7 天；超过 7 天或点了"退出登录"就要重新登录。
- **只能在本机登录**：平台只监听 `127.0.0.1`，同一局域网的其他电脑、手机打不开。

**6. 常用命令**：每条命令前面都要加 `PQP_HOME=~/pqp-home`。

| 命令 | 作用 |
|---|---|
| `./scripts/pqp-status.sh` | 查看数据库和服务是否在运行 |
| `./scripts/pqp-stop.sh` | 停止 |
| `./scripts/pqp-restart.sh` | 重启 |
| `./scripts/pqp-logs.sh api -f` | 查看日志 |
| `./scripts/pqp-user.sh list` | 管理登录账号（也支持 create / disable / enable） |
| `./scripts/pqp-backup.sh create` | 加密备份本机数据库（第一次使用前先运行 `keygen`） |

平台只监听本机地址 `127.0.0.1`，局域网里的其他设备访问不到。

**使用举例**：
- 登录后在顶部搜索框输入 `NVDA`，打开个股页看 K 线和估值。
- 在"期权情报 → 深度虚值扫描器"里点 `MU`，再点表格里的任意一行，看这个合约的风险。
- 打开"CTA 趋势"，看观察池里趋势最强和最弱的股票；在"信号解释"里输入 `NVDA` 看每一类信号怎么算出来；在"回测"里点"运行回测"（几分钟后自动显示结果）。

## 开发和测试

```bash
uv run pytest                 # 后端测试
uv run mypy src               # 类型检查
uv run ruff check src tests   # 代码风格
cd web && npm test            # 网页测试
```

架构和开发规则见 `CLAUDE.md`，各功能的设计文档在 `docs/project/`。

## 注意

- API Key 只放在 `.env` 里。`.env` 已经被 `.gitignore` 排除，不要提交它。
- 平台的所有信号和规则都没有经过历史校准，只供研究参考，不能直接作为交易依据。
