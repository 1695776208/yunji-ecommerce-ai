# AGENTS.md — 《云集优选》AI 电商运营平台开发与协作指南

> 本文件面向 AI 编程助手与新接入账号，用于快速了解目录结构、LangGraph/RAG 架构、本地启停测试命令与工程避坑要点。完整功能说明与部署步骤见 [README.md](README.md) 及 [miniprogram/README.md](miniprogram/README.md)。

---

## 1. 项目概览与端口约定

面向中小电商的全栈 AI 运营与下单系统，包含后端 API、管理后台与微信原生小程序三端。

| 模块 | 目录 | 本地端口 | 技术栈与说明 |
| :--- | :--- | :--- | :--- |
| FastAPI 后端 | `server/` | `:3000` | Python 3.11 + FastAPI + SQLAlchemy 2 (MySQL 8) + Milvus/Zilliz + LangGraph；健康检查 `GET /api/health` |
| Vue 3 管理后台 | `web/` | `:8081` | Vue 3 + TypeScript + Vite 6 + Pinia + Element Plus + ECharts（10 个视图，含多平台自动获客中心与 Agent 观测看板） |
| 微信小程序 | `miniprogram/` | — | 原生微信小程序（17 个页面：15 个 C 端购物页 + 2 个坐席端页），后端地址见 `miniprogram/config.js` |
| 小程序校验工具 | `tools/mp-auto/` | — | Node 自动化页面/WXML 本地检查脚本 |

---

## 2. 核心目录地图

```text
server/
├── app/
│   ├── main.py / run.py         # FastAPI 入口、X-Trace-Id 透传、错误映射、静态 /uploads & /media 托管
│   ├── microservice_ai.py       # 独立 AI Agent & 媒体编排微服务入口（X-Internal-Secret 鉴权 + BizServiceClient）
│   ├── config.py / db.py        # 配置与数据库连接
│   ├── bootstrap.py / migrate.py / seed_knowledge.py  # 建库初始化、联合索引与迁移、知识库种子
│   ├── api/                     # 19 个业务路由模块（含 showcase.py 小程序同步、acquisition.py 多平台自动获客）
│   ├── agent/                   # LangGraph 三图编排（approval_graph 已升级 WAL 持久化 SqliteSaver Checkpointer）
│   │   ├── customer_graph.py    # C 端客服：规则早停 -> 0.95 语义缓存 -> 混合 RAG -> 空检索拒答 -> LLM -> 合规后检
│   │   ├── ops_agent.py         # B 端运营多工具 ReAct（支持多跳复合提问、库存/舆情/合规工具，max_steps=6 / recursion_limit=16）
│   │   ├── approval_graph.py    # 高风险操作 interrupt() 人工审批断点（持久化 SqliteSaver，重启不丢）
│   │   └── state.py / tools.py  # 图状态定义与工具注册
│   ├── models/ & schemas/       # 20 张 ORM 表模型（含 miniprogram_showcases 与 acquisition_* 获客表）与 Pydantic Schema
│   └── services/                # 核心能力层（含 storage.py OSS SigV4 预签名直传、task_queue.py 幂等异步任务状态机）：
│       ├── llm.py / llm_trace.py        # DeepSeek 主 + 智谱 glm-4-flash 三态熔断容灾；环形缓存 + JSONL Trace
│       ├── rag.py / vectorstore.py / embedding.py / reranker.py / semantic_cache.py
│       ├── intent.py / ops_intent.py / onnx_router.py / validator.py / text_quality.py
│       ├── content_factory.py / shot_writer.py / poster_planner.py / poster_composer.py
│       ├── render.py / video_gen.py / image_analysis.py / image_gen.py / vision.py
│       ├── inventory.py / forecast.py / opinion.py / opinion_excel.py / sentiment.py / excel_import.py
│       └── wxpay.py / pdd_client.py / pdd_link.py / agent_auth.py / agent_ops.py / order_card.py
├── deploy/                      # Milvus standalone、2C2G 轻量部署 (docker-compose.lite.yml) & 微服务编排 (docker-compose.microservices.yml)
├── scripts/                     # benchmark_high_concurrency.py（压测）、seed_live_demo_activity.py（真实演示数据）、generate_flow_ads.py（可选 Flow 批量生图/视频）
├── evals/                       # high_concurrency_benchmark_report.md/.json
├── tests/                       # 32 个测试文件（430 条 unittest 用例，兼容 pytest）
└── .env.example                 # 环境变量模板

web/
├── vite.config.ts               # :8081，代理 /api、/uploads、/media 到 VITE_API_TARGET (默认 :3000)
└── src/
    ├── api/                     # client.ts / adapters.ts / mock.ts
    └── views/                   # Dashboard, ContentFactory, CustomerService, AgentMonitor, AutoAcquisition,
                                 # Products, Inventory, Knowledge, Orders, StoryboardEditor
```

---

## 3. 常用开发、启动与验证命令（Windows PowerShell）

### 启动本地服务
```powershell
# 1. 可选：启动本地 Milvus（如使用 Zilliz Cloud 可跳过）
cd server\deploy
docker compose up -d

# 2. 启动后端（需本机 MySQL 3306 运行且存在 eshop_ai 库）
cd server
python -m app.run
# 启动后验证：Invoke-RestMethod http://127.0.0.1:3000/api/health

# 3. 启动管理后台（联调真实后端请确认 web\.env 中 VITE_USE_MOCK=false）
cd web
npm run dev
```
> 根目录提供 `start.bat` / `stop.bat` 一键启停（自动探测 `PATH` 中的 Python，若未加入 `PATH` 可在 `start.bat` 顶部手动设置 `PY`）。

### 自动化测试、压测与构建校验
```powershell
# 后端全量单元测试（unittest 或 pytest 均可，零外网 Key 可跑）
cd server
python -m unittest discover -s tests -t .
# 或按关键词定向运行 pytest
pytest -v -k "rag or intent or validator"

# 高并发、5M 带宽 OSS 剥离与 10 万订单游标分页压测
cd server
python scripts/benchmark_high_concurrency.py

# 前端 TypeScript 类型检查 + 生产打包
cd web
npm run build
```

---

## 4. 关键源码事实与降级机制（AI 修改代码前必读）

1. **前端 Mock 开关陷阱**：`web/.env.example` 默认 `VITE_USE_MOCK=true`（纯前端演示模式）。若发现管理后台不发真实后端请求，第一时间检查 `web/.env` 是否改为 `VITE_USE_MOCK=false`。
2. **静态资源代理**：`web/vite.config.ts` 同时代理 `/api`、`/uploads` 和 `/media` 到后端 `:3000`；改动后端静态挂载路径时必须同步检查 Vite 代理与生产 Nginx 配置。
3. **无外部 Key 优雅降级**：
   - 未配 `LLM_API_KEY`：内容生成返回明确的 `503`（`code: 50001`），客服和运营 Agent 自动走规则/确定性兜底；
   - **AI 海报工厂 & AI 视频工厂（独立并列入口）**：支持多引擎自动/手动路由——生图支持 `Google Flow (Nano Banana 3 / 2.1)`、魔搭社区 `Qwen/Qwen-Image-Edit`、阿里云千问 `qwen-image-2.0 / 3.0`、硅基流动、智谱与 Gemini，支持 `POST /api/posters/plan` 先看图审稿再出图与 `POST /api/posters/{id}/chat-edit` 对话改图；视频支持 `Google Flow (Omni 1.2 / Veo 3.1)`、阿里云百炼/千问通义万相（`wan2.7-r2v` / `wan2.6-i2v-flash` / `wan2.2-i2v-flash`）、Gemini / Veo 与智谱，未配视频 Key 时自动回落本地 `FFmpeg + edge-tts`；两者均支持通过 `POST /api/showcase/publish` 一键幂等同步至微信小程序；
   - **Google API / Google Flow 凭据隔离提示**：仓库不含任何个人 Google API Key 或 `gflow` 登录会话；新部署者如需启用 Google Gemini API 须自备 `GEMINI_API_KEY`（多媒体模型需开启结算并设 `GEMINI_BILLING_ENABLED=true`，国内按需配 `VIDEO_PROXY`），如需启用 Google Flow CLI 须本机登录个人 `gflow` 账号并在 `server/.env` 填入个人 `GFLOW_PROFILE` / `GFLOW_PROJECT_ID`，否则可直接使用国内多引擎或本地 FFmpeg 兜底；
   - `EMBEDDING_PROVIDER=auto`：优先使用 `EMBEDDING_API_KEY`（SiliconFlow 云端 `BAAI/bge-m3`），余额不足/异常时 `rag.search` 自动降级为空结果不抛 500，否则回落本地 `EMBEDDING_MODEL_PATH`；
   - **本地 INT8 ONNX 意图路由器（`server/app/services/onnx_router.py`）**：`server/models/intent_router/{customer,ops}/` 存放 `BAAI/bge-base-zh-v1.5` Selective-INT8（`QUInt8` + `per_channel=True`）模型（146 MB，本机 CPU P50=63ms，缺失依赖或模型时自动回落规则引擎）；`intent.detect_hybrid()` / `ops_intent.detect_hybrid()` 实现 L0 规则 → L1 ONNX + 温度校准 → L2 门控，保留纯函数 `detect()` 100% 向后兼容；并新增 SSE 真流式接口 `POST /api/ops/ask/stream` 与 `POST /api/chat/send/stream`（`router → cards/citations → token → done`）；评测报告见 `server/evals/intent_router_eval_report.md`。
4. **视觉特征提取 (`server/app/services/image_analysis.py`)**：默认走纯 PIL/NumPy 确定性算法（颜色量化、背景平坦度、主体边界框，零 API 成本），仅在配置 VLM 时补全语义标签。
5. **高风险审批图边界 (`server/app/agent/approval_graph.py`)**：完整跑通 LangGraph `interrupt()` + `Command(resume)` 断点审批流，当前 `_execute_or_reject()` 仅返回执行/驳回状态，不直接修改业务订单表；如需接入真实写库操作，需先确认业务影响并补充事务与单测。
6. **Agent 可观测性 (`server/app/services/llm_trace.py`)**：使用内存 `deque(maxlen=500)` + JSONL 落盘为 `AgentMonitor.vue` 提供实时 P50/P95、Token、缓存命中率与熔断器状态；同时支持 LangSmith 追踪。

---

## 5. 协作红线与工程避坑

- **批处理文件 ASCII 红线**：`start.bat` 与 `stop.bat` **严禁写入中文或非 ASCII 字符**（目录名含中文，`cmd.exe` 解析非 ASCII 批处理会乱码，路径统一通过 `%~dp0` 动态获取）。
- **严禁读取、打印或提交敏感文件**：`server/.env`、`web/.env`、`server/certs/` 下支付私钥证书、`miniprogram/project.private.config.json`。新增配置项须同步更新 `server/.env.example`。
- **勿随意修改或提交非代码/产物目录**：`shots/`、`video/`、`配音试听/`、演示 `*.mp4` / `*.mp3` / `*.miora` / `*.srt`、`server/data/uploads/`、`server/data/media/`、`server/data/traces/`、`server/data/flow_ads/`、`server/data/*.db*`、`server/deploy/milvus_data/`。
- **确定性优先**：价格核对、库存补货公式、广告法合规校验、评论去重/统计全部由确定性 Python 代码执行，不要把精确计算或硬合规门禁交回纯 LLM 自由发挥。
- **改动后验证**：修改 `server/app/` 后运行对应单测（或全量 `unittest` / `pytest`）；修改 `web/src/` 后运行 `npm run build`。
