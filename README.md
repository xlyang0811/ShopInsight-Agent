# ShopInsight · 电商销售波动分析与经营复盘 Agent

![Python](https://img.shields.io/badge/Python-3.14-414246) ![React](https://img.shields.io/badge/React-19-414246) ![LangGraph](https://img.shields.io/badge/LangGraph-1.x-786035) ![License](https://img.shields.io/badge/License-MIT-786035)

[经营案例](#经营案例) · [技术栈](#技术栈) · [快速开始](#快速开始) · [数据口径](#数据口径)

为电商运营人员提供自然语言分析工作台。复盘销售变化时，可以先确认整体涨跌，再限定商品或人群范围继续追问，减少反复改写 SQL 和核对统计口径的工作。

![ShopInsight 经营概览，展示月度成交额、每日趋势、商品归属、城市等级和会员结构](assets/overview.png)

| 经营问题 | 工作台提供的结果 |
| --- | --- |
| 3 月 10 日有多少笔订单？ | 按订单号去重的订单量，附统计日期与单位 |
| 3 月 2 日至 4 日销售额为什么先升后降？ | 核验主要转折，分别计算各段订单量与客单价的贡献 |
| 两期相比，哪些群体对销售变化影响最大？ | 分组差额、净贡献率，以及满足指定条件后的细分结果 |
| 只看自营呢？ | 沿用可继承的时间条件，按新的筛选范围重新计算 |

## 经营案例

> 3 月 15—16 日与 3 月 1—2 日相比，销售额变了多少？如果自营商品对整体降幅的净贡献超过 90%，再看看自营商品中 PLUS 和非 PLUS 用户分别少买了多少钱。

![条件分析结果，左侧为经营问题和回答，右侧为自营与第三方贡献、会员变化及两期明细](assets/sales-analysis.png)

**整体销售额从 402.73 万元降至 224.64 万元，减少 178.09 万元。** 自营商品减少 186.70 万元，第三方商品增长 8.61 万元，抵消了部分降幅。

| 商品归属 | 销售额变化（元） | 占整体净变化 |
| --- | ---: | ---: |
| 自营 | −1,866,990.29 | 104.84% |
| 第三方 | +86,126.38 | −4.84% |
| 合计 | −1,780,863.91 | 100.00% |

**为什么自营贡献会超过 100%？** 净贡献率等于分组销售额差额除以整体差额。第三方销售额上升，使整体降幅小于自营降幅。

自营净贡献超过 90%，符合进一步分析的条件。以下仅统计自营商品，分母改为自营销售额差额。

| 自营顾客 | 销售额变化（元） | 占自营净变化 |
| --- | ---: | ---: |
| 非 PLUS | −1,139,633.55 | 61.04% |
| PLUS | −727,356.74 | 38.96% |

自营降幅中，非 PLUS 用户贡献了约六成。要判断这一群体是订单变少还是每单花费降低，可以继续对比订单量和客单价。仅凭会员分组无法判断会员政策的因果影响。

### Agent 监控 · 如何确认会员分析只统计了自营商品？

上面的经营报告使用固定流程生成。下图展示本地完整版中，动态 Agent 回答同一问题时的一次真实请求。两次分析得到的销售额差额和会员分组金额一致。

![Agent 监控页面，展示两期对比、经营归属贡献分析、自营范围筛选及会员分组的执行顺序与耗时](assets/agent-monitor.png)

**重点看两次分组分析之间的范围筛选。** 第一次 `analyze_contribution` 比较自营与第三方对整体变化的贡献。自营净贡献率达到 104.84%，超过 90% 的门槛，系统才调用 `filter_scope` 限定自营商品。第二次分组分析在这个范围内比较 PLUS 与非 PLUS 用户，因此两组金额加起来对应自营降幅。

图中仅保留这一条提问，已隐藏请求和会话标识。顶部统计只反映该次请求，工具耗时包含其下的 SQL 耗时。公开版仅展示截图，未附带监控服务或原始日志。

## 技术栈

| 层次 | 技术与用途 |
| --- | --- |
| 交互 | React 19、TypeScript、Vite、Tailwind CSS，展示经营概览、对话、分析记录和数据字典 |
| 服务 | Python 3.14、FastAPI、SSE，提供流式查询与分析接口 |
| 任务编排 | LangGraph 管理查询计划校验与趋势分析，AgentLoop 和 Function Calling 调度受限业务工具 |
| 指标检索 | Qdrant 召回语义相近的指标和字段，Elasticsearch 匹配枚举，BGE 提供中文向量 |
| 数据计算 | MySQL 8、SQLAlchemy、Decimal，完成明细聚合、去重和贡献拆解 |
| 本地环境 | Docker Compose 管理依赖服务，uv 和 pnpm 锁定依赖版本 |

## 快速开始

**运行前先准备数据和模型。** 本仓库提供本地运行源码，使用 2018 年 3 月京东匿名品类样本。原始交易文件、模型权重和访问凭据均需自行准备。下面命令使用 PowerShell，均从仓库根目录开始。

### 1. 安装依赖

准备 Git、uv、Node.js 22、pnpm 10 和支持 Linux 容器的 Docker Compose。建议在独立本地环境运行，避免端口与现有服务冲突。

```powershell
git clone https://github.com/xlyang0811/ShopInsight-Agent.git
Set-Location ShopInsight-Agent
uv python install 3.14
uv sync --frozen
pnpm --dir frontend install --frozen-lockfile
Copy-Item .env.example .env
```

### 2. 配置本地环境

在根目录的 `.env` 填写以下五项。只在首次初始化时复制模板，避免覆盖已配置的文件。

| 变量 | 如何填写 |
| --- | --- |
| `LLM_BASE_URL` | 模型供应商提供的 OpenAI 兼容接口根地址，按供应商要求包含版本路径 |
| `LLM_MODEL` | 支持工具调用和结构化输出的模型 ID |
| `LLM_API_KEY` | 本地使用的模型访问密钥 |
| `MYSQL_PASSWORD` | 新建的应用数据库密码 |
| `MYSQL_ROOT_PASSWORD` | 独立的数据库初始化密码，与应用密码不同 |

数据库密码可分别使用 `uv run python -c "import secrets; print(secrets.token_hex(24))"` 在本机生成。不要把凭据放进前端变量、源码或提交记录。向外部模型发送问题及业务上下文前，请确认数据使用权限。

### 3. 准备本地资源

| 文件位置 | 资源 |
| --- | --- |
| `data/jd/raw/` | 获授权的 [MSOM Data Driven Challenge 2020 数据](https://huggingface.co/datasets/a6687543/MSOM_Data_Driven_Challenge_2020)，保留原始 CSV 文件名与表头 |
| `docker/embedding/bge-large-zh-v1.5/` | [BAAI/bge-large-zh-v1.5](https://huggingface.co/BAAI/bge-large-zh-v1.5) 的完整模型文件，目录内应直接包含 config.json |
| `docker/elasticsearch/plugins/elasticsearch-analysis-ik-8.19.10.zip` | 与 Elasticsearch 8.19.10 匹配的 [IK 分词插件](https://github.com/infinilabs/analysis-ik)，保留压缩包 |

三份数据文件分别为 `JD_order_data.csv`、`JD_sku_data.csv`、`JD_user_data.csv`。概览脚本校验固定样本的行数、金额和去重统计，其他数据集需要重新适配。

### 4. 初始化数据库和知识索引

首次启动使用全新的专用数据卷。检查 3306、9200、6333、6334、8081 端口可用。Compose 文件位于 docker 目录，显式传入根目录的环境文件。

```powershell
docker compose --env-file .env -p shopinsight -f docker/docker-compose.yaml up -d --build
docker compose --env-file .env -p shopinsight -f docker/docker-compose.yaml ps
```

等待 MySQL、Elasticsearch、Qdrant 和向量服务就绪，再逐条执行以下命令。任何一步出错请先排查，核对通过后再发布数据视图。

```powershell
New-Item -ItemType Directory -Force data/jd/runs
Set-Content -Path data/jd/runs/.current_run -Value "initial" -Encoding ascii
uv run python -m app.scripts.jd.inspect_jd
uv run python -m app.scripts.jd.jd_pipeline plan
uv run python -m app.scripts.jd.jd_pipeline import
uv run python -m app.scripts.jd.jd_pipeline verify
uv run python -m app.scripts.jd.jd_pipeline publish
uv run python -m app.scripts.jd.jd_rag build
uv run python frontend/scripts/jd_overview.py
```

最后一条命令生成概览页依赖的本地汇总文件。只需查看概览时，准备好订单和用户文件、Python 及前端依赖，执行该命令后即可启动前端。智能分析需要完整环境。

### 5. 启动工作台

两个终端分别在仓库根目录运行。

```powershell
# 终端一
uv run python -m uvicorn main:app --host 127.0.0.1 --port 8001
```

```powershell
# 终端二
pnpm --dir frontend dev
```

浏览器打开 [经营概览](http://127.0.0.1:5173/?dataset=jd)，进入「AI 智能分析」，输入“3 月 10 日订单量是多少？”固定样本的参考值为 **10,138 单**。

再次运行时启动已有容器和上述两个终端即可。关闭时在两个终端按 Ctrl+C，再执行 `docker compose --env-file .env -p shopinsight -f docker/docker-compose.yaml stop`。本地会话保存在当前浏览器中，手动提交的反馈保存在本机 data 目录。

## 数据口径

- 订单数按订单号去重，销售额按购买数量乘以成交单价求和，尚未扣除退款。
- 客单价等于销售额除以去重订单数。两期变化按本期减基期计算，整体差额为零时不计算净贡献率。
- 单区间走势取主要峰谷与首末日进行比较，段内可能仍有反向波动。
- 样本只涵盖一个月的匿名品类。无法还原真实商品名，也无法据此推断利润或促销效果。

## 项目来源与许可

参考 [didilili/shopkeeper-agent](https://github.com/didilili/shopkeeper-agent) 框架进行二次开发，保留原项目 [MIT 许可证](LICENSE)。京东样本、模型、字体和插件分别遵循各自的使用条款。
