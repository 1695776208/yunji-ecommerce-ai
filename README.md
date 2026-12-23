# 云集优选

一个面向中小电商的后台运营与下单系统，包含管理后台（Vue 3）、后端服务（FastAPI + MySQL + Milvus）和原生微信小程序三端。

主要做了几块平时电商运营会反复碰到的事：商品与库存补货计算、爆款文案知识库检索、文案/分镜/短视频生成与合规校验、基于 LangGraph 的客服与运营对话、订单售后及评论情绪分析。

## 目录结构

```text
.
├── server/                 # FastAPI 后端
│   ├── app/
│   │   ├── api/            # 路由（商品、订单、支付、内容、海报、分镜、视频、客服、运营等）
│   │   ├── agent/          # LangGraph 工作流：客服对话、运营 ReAct 工具调用、高风险操作人工审批
│   │   ├── models/         # SQLAlchemy ORM 模型
│   │   ├── schemas/        # Pydantic 入参/出参
│   │   └── services/       # RAG、重排、语义缓存、校验、FFmpeg 渲染、TTS、生图/生视频、微信支付等
│   ├── deploy/             # Milvus standalone & 2C2G 轻量一键部署 (docker-compose.lite.yml)
│   ├── tests/              # 单元测试（31 个测试文件）
│   ├── .env.example        # 环境变量模板
│   ├── Dockerfile.lite     # 无 torch 轻量后端镜像（适配云端 BGE-M3 + Zilliz Cloud）
│   ├── requirements.txt
│   └── requirements.lite.txt
├── web/                    # Vue 3 + TypeScript + Element Plus 管理后台
│   └── src/views/          # 9 个页面：大盘、内容工厂、运营助手与舆情、Agent 观测看板、商品、库存预警、知识库、订单、分镜编辑器
├── miniprogram/            # 原生微信小程序（17 个页面，含用户下单、客服、支付与人工坐席端）
├── tools/mp-auto/          # 小程序页面/WXML 本地校验辅助脚本
├── start.bat / stop.bat    # Windows 本地一键启停脚本（使用前需改 Python 路径）
└── .gitignore
```

## 技术栈

- **后端**：Python 3.11、FastAPI、SQLAlchemy 2、PyMySQL、Pydantic 2、LangChain / LangGraph / LangSmith
- **存储与检索**：MySQL 8（业务数据）、Zilliz Cloud / Milvus v2.6.7（向量库）、`BAAI/bge-m3`（1024 维，支持 SiliconFlow 云端 API / 本地切换）
- **大模型与容灾**：主引擎 DeepSeek + 备用智谱 `glm-4-flash` 三态熔断自动切换；`edge-tts` 配音、FFmpeg 合成、可选接 Google Gemini / 智谱 CogVideoX 图生视频
- **管理后台**：Vue 3、TypeScript、Vite 6、Pinia、Vue Router、Element Plus、ECharts
- **小程序**：微信原生小程序（详见 [miniprogram/README.md](./miniprogram/README.md)）

## 功能模块

**管理后台（`web/`）**
- 运营数据大盘：销量、GMV、订单与渠道趋势图
- 商品与库存：商品 CRUD、Excel 导入、库存变动记录，支持拼多多开放平台采集接口（需填 `PDD_*` 凭据）
- 库存预警与促销：按日均销量、提前期和安全库存计算补货建议
- 爆款知识库：素材入库切片、向量化写入 Milvus，支持向量 + bigram 混合检索与可选重排
- AI 内容工厂 & 分镜编辑器：生成文案、分镜与海报，内置违禁词/极限词与价格事实校验（拦截违规项后再出片）
- 视频渲染：未配置视频模型时走 FFmpeg + 运镜 + `edge-tts` 配音 + 字幕合成；配置 Gemini 或 CogVideoX Key 后可切到逐镜 AI 图生视频
- 运营助手与舆情：多工具 ReAct Agent 联动查库存预警、评论舆情并审文案；支持评论 Excel 导入分析
- Agent 观测看板：实时展示三态熔断器、LangGraph 三图编排拓扑、P50/P95 延迟、Token 统计、语义缓存命中率、滑窗摘要数与最近调用 Trace 明细
- 订单与售后：订单列表、售后状态流转、人工坐席接入

**Agent 编排（`server/app/agent/`）**
- `customer_graph.py`：客服多轮对话。规则早停（闲聊、缺单号、改地址、取消等）-> 语义缓存（相似度 >= 0.95 直接命中）-> 混合检索 -> 检索为空时拒答 -> LLM 生成 -> 合规后检。设了 `recursion_limit=12` 和 `MemorySaver` 会话快照；缺 LangGraph 或关闭开关时退回等价顺序流程。
- `ops_agent.py`：运营 ReAct Agent。按问题在一次对话里调用库存预警、评论舆情、文案合规审计等工具，`max_steps=4` / `recursion_limit=10` 防死循环。
- `approval_graph.py`：高风险写操作（退款、强行改地址、批量补货、改价）通过 LangGraph `interrupt` 断点暂停，人工确认同意或拒绝后再恢复执行。

**小程序（`miniprogram/`）**
- 用户端：首页、分类、商品详情、搜索、收藏、购物袋、地址管理、结算、支付页、订单详情、评价、客服对话
- 坐席端：角色切换、会话列表、人工回复对话

## 本地运行

### 1. 环境准备

- Python 3.11+
- Node.js 18+
- MySQL（默认库名 `eshop_ai`）
- Docker（起 Milvus 用）
- FFmpeg（视频合成用）
- 本地 `bge-m3` 向量模型目录（如不需要知识库向量检索，可跳过，接口会降级）

### 2. 启动 Milvus

```bash
cd server/deploy
docker compose up -d
```

### 3. 配置并启动后端

```bash
cd server
pip install -r requirements.txt
cp .env.example .env
# 按本机环境修改 .env 里的数据库密码、EMBEDDING_MODEL_PATH、FFMPEG_PATH
# 以及需要的第三方 Key（LLM_API_KEY 等）
python -m app.run
```

默认监听 `http://127.0.0.1:3000`。启动后可以请求 `GET /api/health` 查看数据库、Milvus、LLM、FFmpeg、生图/视频通道的就绪状态。

未填写第三方 Key 的能力不会报错崩溃：
- 未配 `LLM_API_KEY`：内容生成返回明确的 `503`（code `50001`），客服和运营 Agent 自动走规则/确定性兜底。
- 未配视频模型 Key：自动使用本地 FFmpeg 合成模式。
- 未配 `WXPAY_*` / `PDD_*`：对应支付与采集功能保持未启用状态，不影响其余模块运行。

### 4. 启动管理后台

```bash
cd web
npm install
cp .env.example .env
# 对接本地后端时把 .env 里的 VITE_USE_MOCK 改为 false
npm run dev
```

默认地址 `http://localhost:8081`，Vite 会把 `/api`、`/uploads`、`/media` 代理到 `http://127.0.0.1:3000`。

### 5. 小程序

用微信开发者工具导入 `miniprogram/`，勾选「不校验合法域名」。真机调试需把 `miniprogram/config.js` 的 `BASE_URL` 改为电脑局域网 IP。更多说明见 [miniprogram/README.md](./miniprogram/README.md)。

### 6. 2 核 2G 云服务器轻量一键部署（MySQL + 无 torch 后端 + Nginx）

```bash
cp server/.env.example server/.env  # 填入 MySQL、Zilliz Cloud、SiliconFlow bge-m3 与大模型 Key
docker compose -f server/deploy/docker-compose.lite.yml up -d --build
# 管理后台访问: http://服务器IP:8081 （首次启动自动执行 app.bootstrap 建库与种子初始化）
```

## 测试

后端单元测试位于 `server/tests/`，涵盖意图路由、RAG 降级、合规校验、渲染流程、库存预测、评论分析、LangGraph 编排与微信支付签名等：

```bash
cd server
python -m unittest discover -s tests -t .
```

前端构建与类型检查：

```bash
cd web
npm run build
```

## 说明

- 仓库不包含 `.env`、本地上传媒体、渲染产物、Milvus 数据卷及调试截图。
- `server/.env.example` 与 `start.bat` 里保留了开发机路径示例，换机器运行时直接改成自己的路径即可。
- 涉及微信支付 v3、拼多多开放平台、大模型和视频生成的能力，均需自行申请对应平台的 Key 或商户凭据。
