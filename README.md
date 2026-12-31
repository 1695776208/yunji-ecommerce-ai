# 云集优选（AI 电商全链路运营与下单平台）

面向中小电商的全栈 AI 运营、内容生产与私域下单系统，包含 **管理后台（Vue 3）**、**后端服务（FastAPI + MySQL + Milvus + LangGraph，支持单体轻量与微服务拆分双形态）** 和 **原生微信小程序** 三端。

覆盖中小电商日常核心闭环：**商品与库存补货测算 -> 爆款知识库 RAG 检索 -> AI 海报工厂 & AI 视频工厂（多引擎生成 + 广告法合规门禁 + 一键同步小程序橱窗）-> LangGraph 客服/运营 ReAct/持久化 HITL 审批 -> 订单售后与评论舆情分析 -> Agent 全链路观测**。

---

## 核心升级亮点

1. **极光磨砂玻璃 UI 与 AI 海报 / 视频工厂 2.0 升级**
   - **极光磨砂双色中台 + 黑金轻奢小程序**：管理后台支持极光磨砂玻璃（Liquid Glassmorphism）深浅双色主题一键切换；微信小程序升级磨砂动效、真实站内检索与首页「爆款视频直发」置顶橱窗。
   - **AI 海报工厂**：支持多模态大模型「先看商品图出提示词审稿、确认后再出图」（`POST /api/posters/plan`），一键生成旗舰主视觉 / 生活场景 / 工艺材质细节多张 3:4 商业海报，支持自然语言「对话改图」（`POST /api/posters/{id}/chat-edit`）与多平台种草文案合规门禁。
   - **AI 视频工厂**：支持 5/8/10/15s 音画一体商业大片与真人原生中文口播视频，支持多镜头剧本、单镜对话微调、精简「生成历史」抽屉与成片在线预览；无云端视频 Key 时自动回落本地 `FFmpeg + edge-tts` 合成。
   - **多引擎自动路由与容灾**：生图支持 `Google Flow (Nano Banana 3 / 2.1)`、魔搭社区 `ModelScope (Qwen/Qwen-Image-Edit)`、阿里云千问 `DashScope (qwen-image-2.0 / 3.0)`、硅基流动、智谱 `CogView`、Google Gemini；视频支持 `Google Flow (Omni 1.2 / Veo 3.1)`、阿里云百炼/千问通义万相（`wan2.7-r2v` / `wan2.6-i2v-flash` / `wan2.2-i2v-flash`）、Google Gemini / Veo、智谱 `CogVideoX`。（> **提示**：仓库不含任何个人 API Key 或账号登录态，使用 Google API / Google Flow 或国内云端引擎前需先按下方「[AI 引擎与 Google API 配置说明](#3-配置-ai-引擎与-google-api--google-flow必读)」自行配置。）
2. **爆款海报 & 视频一键同步微信小程序（运营 -> C 端实时闭环）**
   - 新增 `miniprogram_showcases` 橱窗表与 `/api/showcase` 接口：后台生成满意的爆款海报与口播视频后，可一键同步至微信小程序首页「爆款种草区」与商品详情页「海报轮播 / 讲解视频 Tab」，支持同步更新商品主图与**严格幂等防重**。
3. **生产级高并发、持久化与微服务解耦底座**
   - **LangGraph 持久化 Checkpointer**：高风险审批图（`approval_graph.py`）由内存态升级为 **SQLite WAL 持久化 `SqliteSaver`**（预留 `POSTGRES_CHECKPOINT_URI`），服务/容器重启后仍可从 `interrupt()` 断点原样 `Command(resume=...)` 恢复审批。
   - **OSS 对象存储 SigV4 预签名直传（`storage.py`）**：纯标准库零重依赖实现 AWS SigV4 预签名直传（兼容阿里云 OSS / 七牛云 Kodo / MinIO）与本地签名直传双模式，把大图片/视频流量从 2C2G 业务机 5M 出口带宽彻底剥离。
   - **幂等异步任务队列（`task_queue.py`）**：支持 Redis / 本地内存双模、`Idempotency-Key` 并发防重扣费、并发信号量限流、指数退避重试与 `dead_letter` 死信状态机。
   - **10 万级订单联合索引 + `O(log N)` Keyset 游标深分页（`orders.py`）**：新增 `(created_at, id)`、`(status, created_at, id)`、`(client_id, created_at, id)` 联合索引，支持行值元组游标深分页，彻底消除深翻页 `OFFSET` 全表扫描。
   - **微服务拆分部署（`microservice_ai.py`）**：支持平滑拆分为 `biz-service (:3000)` + `ai-service (:3001)` + `Redis` + `MySQL`，提供 `BizServiceClient` 连接池复用、`X-Trace-Id` 全链路透传与 `X-Internal-Secret` 内部服务鉴权。

---

## 高并发与性能优化实测数据

独立压测脚本见 [`server/scripts/benchmark_high_concurrency.py`](./server/scripts/benchmark_high_concurrency.py)，完整报告见 [`server/evals/high_concurrency_benchmark_report.md`](./server/evals/high_concurrency_benchmark_report.md)：

| 压测维度 | 场景说明 | 实测结果 |
| :--- | :--- | :--- |
| **100 并发坐席抢单** | 100 线程争抢同一待接管会话（SQL 原子乐观锁） | 严格 **1 人成功 / 99 人精确冲突拦截**，零超抢校验通过 |
| **100 并发视频任务幂等** | 100 并发携带相同 `Idempotency-Key` 提交任务 | 实际模型/Worker 仅执行 **1 次**（拦截 99 次重复提交），防重复扣费 |
| **5M 带宽 OSS 外链剥离** | 5 并发拉图+视频与 15 并发下单 API 争抢 5M 出口 | 核心 API P95 延迟从 `13205.44 ms` 降至 **`95.88 ms`**（**137.7x 压降**） |
| **10 万行订单状态筛选** | 联合索引 `idx_orders_status_created_id` 查最新 20 笔 | `17.175 ms` -> **`0.027 ms`**（**636.1x 加速**） |
| **10 万行订单第 4001 页深分页** | `OFFSET 80000` vs 行值元组 Keyset 游标分页 | `4.556 ms`（无索引 `131.24 ms`）-> **`0.029 ms`**（**157.1x 加速**，逐行 100% 一致） |

---

## 目录结构

```text
.
├── server/                     # FastAPI 后端
│   ├── app/
│   │   ├── main.py             # 主业务服务入口（X-Trace-Id、统一错误处理、静态资源托管）
│   │   ├── microservice_ai.py  # 独立 AI Agent & 媒体编排微服务入口（端口 :3001）
│   │   ├── api/                # 18 个路由模块（商品、订单、支付、橱窗同步、海报、分镜、视频、上传预签名、客服、运营、观测等）
│   │   ├── agent/              # LangGraph 三图编排：客服对话、运营 ReAct、WAL 持久化高风险人工审批
│   │   ├── models/ & schemas/  # 17 张 SQLAlchemy ORM 表模型（含 miniprogram_showcases）与 Pydantic Schema
│   │   └── services/           # RAG、重排、语义缓存、合规校验、OSS 直传、幂等任务队列、多引擎生图/生视频、FFmpeg/TTS、微信支付等
│   ├── deploy/                 # Milvus standalone、2C2G 轻量部署 (docker-compose.lite.yml) & 微服务编排 (docker-compose.microservices.yml)
│   ├── scripts/                # 高并发压测脚本 (benchmark_high_concurrency.py) 与演示数据脚本
│   ├── evals/                  # 高并发与性能优化压测报告 (high_concurrency_benchmark_report.md/.json)
│   ├── tests/                  # 单元测试（32 个测试文件，430+ 用例，零外网 Key 可运行）
│   ├── .env.example            # 环境变量模板
│   ├── Dockerfile.lite         # 无 torch 轻量后端镜像（适配云端 BGE-M3 + Zilliz Cloud）
│   ├── requirements.txt
│   └── requirements.lite.txt
├── web/                        # Vue 3 + TypeScript + Element Plus 管理后台
│   └── src/views/              # 9 个视图：运营大盘、AI 海报工厂、AI 视频工厂、运营助手与舆情、Agent 观测看板、商品、库存预警、知识库、订单
├── miniprogram/                # 原生微信小程序（17 个页面，含爆款海报/视频橱窗、购物下单、客服与坐席端）
├── tools/mp-auto/              # 小程序页面/WXML 本地校验辅助脚本
├── start.bat / stop.bat        # Windows 本地一键启停脚本（自动检测 PATH 中的 Python）
└── .gitignore
```

---

## 技术栈

- **后端框架**：Python 3.11、FastAPI、SQLAlchemy 2、PyMySQL、Pydantic 2、LangChain / LangGraph / LangSmith
- **存储、检索与队列**：MySQL 8（联合索引 + Keyset 游标分页）、Zilliz Cloud / Milvus v2.6.7（向量检索）、`BAAI/bge-m3`（1024 维，支持 SiliconFlow 云端 API / 本地切换）、Redis（幂等任务队列，无 Redis 自动降级本地内存）、S3/OSS SigV4 预签名直传
- **大模型与多模态引擎**：
  - 文本与容灾：主引擎 DeepSeek + 备用智谱 `glm-4-flash` 三态熔断自动切换，支持阿里云千问 `qwen4-max` 视觉看图规划
  - 生图与海报：Google Flow (`Nano Banana 3 / 2.1`)、魔搭社区 (`Qwen/Qwen-Image-Edit`)、阿里云千问 (`qwen-image-2.0 / 3.0`)、硅基流动、智谱 `CogView`、Google Gemini
  - 视频与配音：Google Flow (`Omni 1.2 / Veo 3.1`)、阿里云通义万相 (`wan2.7-r2v` / `wan2.6-i2v-flash`)、Google Gemini / Veo、智谱 `CogVideoX`、本地 `FFmpeg + edge-tts` 兜底
- **管理后台**：Vue 3、TypeScript、Vite 6、Pinia、Vue Router、Element Plus、ECharts
- **小程序**：微信原生小程序（详见 [miniprogram/README.md](./miniprogram/README.md)）

---

## 功能模块

### 管理后台（`web/`）
- **运营数据大盘**：销量、GMV、订单、7 日趋势预测与评论情绪分布
- **AI 海报工厂**：多模态看图出提示词审稿 -> 多张差异化 3:4 商业海报生成 -> 自然语言对话改图 -> 多平台文案广告法/价格事实门禁 -> 一键同步微信小程序
- **AI 视频工厂**：智能分镜/口播剧本生成 -> 音画一体 AI 商业宣传片生成或本地 FFmpeg+TTS 合成 -> 单镜微调 -> 一键同步微信小程序首页与商品详情页
- **商品与库存**：商品 CRUD、Excel 导入、库存变动记录、拼多多开放平台采集接口（需配置 `PDD_*`）
- **库存预警与促销**：按近 7 天日均销量、采购提前期与安全库存计算补货建议与促销策略
- **爆款知识库**：文档/素材入库切片、向量化写入 Milvus，支持向量 + bigram 混合检索与可选重排
- **运营助手与舆情**：多工具 ReAct Agent 联动查库存预警、评论舆情并审文案；支持一键导入小程序真实评价或上传评论 Excel 归因分析
- **Agent 观测看板**：实时展示三态熔断器、LangGraph 三图编排拓扑、Checkpointer 持久化状态、P50/P95 延迟、Token 统计、语义缓存命中率与最近调用 Trace 明细
- **订单与售后**：订单列表（兼容页码与 Keyset 游标分页）、售后状态流转、人工坐席接入

### LangGraph Agent 编排（`server/app/agent/`）
- **`customer_graph.py`**：客服多轮对话。支持单句多商品识别（问句显式商品优先于页面绑定商品）、规则早停 -> 语义缓存（相似度 >= 0.95 直接命中）-> 混合 RAG -> 空检索拒答 -> LLM 生成 -> 合规后检；设 `recursion_limit=12` 并在缺 LangGraph 或关闭开关时退回等价顺序流程。
- **`ops_agent.py`**：运营多工具 ReAct Agent。支持多跳复合经营提问（如单轮同时查询多款商品库存、今日订单与差评舆情），自动组合库存预警、评论舆情、文案合规审计等工具，`max_steps=6` / `recursion_limit=16` 防止死循环并在主模型波动时自动平滑兜底。
- **`approval_graph.py`**：高风险写操作（退款、强行改地址、批量补货、改价）通过 LangGraph `interrupt()` 断点挂起，使用 **SQLite WAL 持久化 `SqliteSaver`** 保存快照，重启不丢状态，人工确认同意/驳回后 `Command(resume=...)` 恢复执行。

### 微信小程序（`miniprogram/`）
- **用户购物端**：首页（含后台实时下发的爆款海报与口播讲解视频种草橱窗）、分类、商品详情（主图/AI 海报轮播与 AI 讲解视频 Tab 切换）、搜索、收藏、购物袋、地址管理、结算、支付页、订单详情、评价、智能客服对话
- **人工坐席端**：角色切换、待接管会话抢单列表（SQL 原子乐观锁防超抢）、人工实时回复对话

---

## 本地运行

### 1. 环境准备

- Python 3.11+
- Node.js 18+
- MySQL 8（默认库名 `eshop_ai`）
- Docker（可选：启动本地 Milvus 或微服务编排）
- FFmpeg（本地视频合成兜底用）
- 本地 `bge-m3` 模型目录或 SiliconFlow 云端 Embedding API（未配置时接口自动降级，不影响其余模块启动）

### 2. 启动 Milvus（如使用 Zilliz Cloud 可跳过）

```bash
cd server/deploy
docker compose up -d
```

### 3. 配置 AI 引擎与 Google API / Google Flow（必读）

> **重要提示**：本开源仓库**不包含**作者本机的任何 API Key、Google 账号会话或支付凭据。如果你直接克隆运行，演示中用到的 **Google Flow / Google Gemini** 海报与真人口播视频通道**无法直接复用作者环境**，请务必按下方说明配置**你自己的 API Key 或账号授权**，或切换为国内平替/本地免费合成引擎：

#### 方式 A：使用 Google Gemini API（官方 API Key）
1. 前往 [Google AI Studio](https://aistudio.google.com/apikey) 申请你自己的 `GEMINI_API_KEY`，填入 `server/.env`：
   ```dotenv
   GEMINI_API_KEY=你的_Google_AI_Studio_API_Key
   GEMINI_BILLING_ENABLED=true          # 生图/生视频模型需已在 Google Cloud 绑定结算
   IMAGE_PROVIDER=google                # 或保持 auto 自动选择
   VIDEO_PROVIDER=google                # 或 google_veo
   VIDEO_PROXY=http://127.0.0.1:7890    # 国内网络环境按需填写本地代理，直连留空
   ```
2. 注意：未绑定结算的 Google Free Tier 对 `gemini-omni-1.2-flash` / `veo-3.1` / `nano-banana` 等多媒体模型配额通常为 0；若暂无 Google 付费配额，可直接采用方式 B 或方式 C。

#### 方式 B：使用 Google Flow CLI（`gflow`，复现演示同款 Nano Banana 3 海报 + Omni 1.2 真人口播）
1. 在本机安装 `gflow-cli` 并登录**你自己的 Google Flow 账号**（确保账号具备 Flow 生成额度）：
   ```bash
   uv tool install gflow-cli
   gflow auth login
   gflow auth status
   ```
2. 在 `server/.env` 中填入你自己的 profile 名称与项目 ID：
   ```dotenv
   IMAGE_PROVIDER=google_flow
   VIDEO_PROVIDER=google_flow
   GFLOW_BIN=gflow
   GFLOW_PROFILE=你的_gflow_profile_名
   GFLOW_PROJECT_ID=你的_Flow_项目_UUID
   ```

#### 方式 C：免代理国内平替 & 零 Key 本地兜底（无 Google 账号也能完整跑通）
- **核心文本对话 / Agent / 运营助手**：在 `server/.env` 填入你自己的 `LLM_API_KEY`（DeepSeek）及可选备选 `LLM_FALLBACK_API_KEY`（智谱 `glm-4-flash`）。
- **商业海报生图**：填入魔搭社区 `MODELSCOPE_API_KEY`、阿里云千问 `DASHSCOPE_API_KEY` 或硅基流动 `EMBEDDING_API_KEY` 即可自动路由，无需 Google 账号。
- **宣传视频生成**：填入阿里云百炼/千问 `DASHSCOPE_API_KEY`（通义万相）或智谱 `VIDEO_API_KEY`；**即便完全不配任何云端视频 Key，系统也会自动降级为本地 `FFmpeg + edge-tts` 合成带货短视频**，不会崩溃。

### 4. 配置并启动后端

```bash
cd server
pip install -r requirements.txt
cp .env.example .env
# 按本机环境修改 server/.env 里的数据库密码与上方所需的第三方模型 Key
python -m app.run
```

默认监听 `http://127.0.0.1:3000`。启动后请求 `GET /api/health` 可查看数据库、Milvus、LLM、FFmpeg、对象存储与生图/视频引擎就绪状态。

未填写第三方 Key 时各模块均会优雅降级、不会崩溃：
- 未配 `LLM_API_KEY`：文案/剧本生成返回明确的 `503`（`code: 50001`），客服与运营 Agent 自动走规则/确定性兜底。
- 未配 Google API / Google Flow / 云端视频 Key：视频自动回落本地 FFmpeg + `edge-tts` 合成模式。
- 未配 `OSS_*` / `REDIS_URL`：存储自动走本地签名直传、异步任务队列自动走本地内存模式。
- 未配 `WXPAY_*` / `PDD_*`：对应支付与采集功能保持未启用状态，不影响其余模块运行。

### 5. 启动管理后台

```bash
cd web
npm install
cp .env.example .env
# 对接本地真实后端时请将 web/.env 里的 VITE_USE_MOCK 改为 false
npm run dev
```

默认访问 `http://localhost:8081`，Vite 自动将 `/api`、`/uploads`、`/media` 代理到 `http://127.0.0.1:3000`。

### 6. 启动微信小程序

用微信开发者工具导入 `miniprogram/`，勾选「不校验合法域名」。真机调试需将 `miniprogram/config.js` 的 `BASE_URL` 改为电脑局域网 IP。更多说明见 [miniprogram/README.md](./miniprogram/README.md)。

---

## 生产部署方案

### 方案 A：2 核 2G 云服务器轻量一键部署（MySQL + 无 torch 后端 + Nginx）

```bash
cp server/.env.example server/.env  # 填入 MySQL、Zilliz Cloud、SiliconFlow bge-m3 与大模型 Key
docker compose -f server/deploy/docker-compose.lite.yml up -d --build
# 管理后台访问: http://服务器IP:8081 （首次启动自动执行 app.bootstrap 建库与种子初始化）
```

### 方案 B：业务与 AI 微服务拆分部署（`biz-service:3000` + `ai-service:3001` + Redis + MySQL）

```bash
cp server/.env.example server/.env  # 建议配置 STORAGE_BACKEND=s3、OSS_* 与 INTERNAL_SERVICE_SECRET
docker compose -f server/deploy/docker-compose.microservices.yml up -d --build
# 交易/商品/订单/橱窗路由至 biz-service:3000；Agent/RAG/海报/视频路由至 ai-service:3001
```

---

## 测试与压测

后端全量单元测试（32 个测试文件，430+ 用例，零外网 Key 可直接运行）：

```bash
cd server
python -m unittest discover -s tests -t .
```

高并发、5M 带宽 OSS 对比与 10 万订单索引/游标分页综合压测（独立临时库，零污染线上数据）：

```bash
cd server
python scripts/benchmark_high_concurrency.py
```

前端 TypeScript 类型检查与生产构建：

```bash
cd web
npm run build
```

---

## 安全与仓库说明

- `.gitignore` 已严格排除 `.env`、`server/.env`、`web/.env`、微信支付私钥/证书（`server/certs/*`、`*.pem`、`*.key`）、运行时检查点库（`*.db*`）、本地上传与渲染产物、Milvus 数据卷、演示录屏及调试截图。
- 涉及微信支付 v3、拼多多开放平台、OSS 对象存储、大模型及生图/生视频引擎的能力，均需在本地 `server/.env` 自行填入对应平台凭据，切勿将真实密钥提交到代码仓库。
