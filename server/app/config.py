"""集中配置：零依赖读取 .env，避免引入 pydantic-settings / python-dotenv。"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env(path: Path) -> None:
    """极简 .env 解析：只认 KEY=VALUE，不覆盖已存在的系统环境变量。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_env(BASE_DIR / ".env")


class Settings:
    APP_NAME = "云库存优选 AI 运营平台"
    API_PREFIX = "/api"
    VERSION = "1.0.0"

    DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
    DB_PORT = int(os.getenv("DB_PORT", "3306"))
    DB_USER = os.getenv("DB_USER", "root")
    DB_PASSWORD = os.getenv("DB_PASSWORD", "")
    DB_NAME = os.getenv("DB_NAME", "eshop_ai")

    MILVUS_URI = os.getenv("MILVUS_URI", "http://127.0.0.1:19530")
    MILVUS_TOKEN = os.getenv("MILVUS_TOKEN", "").strip()
    MILVUS_COLLECTION = os.getenv("MILVUS_COLLECTION", "knowledge_chunks")

    EMBEDDING_MODEL_PATH = os.getenv(
        "EMBEDDING_MODEL_PATH", "./models/bge-m3"
    )
    EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "1024"))
    EMBEDDING_DEVICE = os.getenv("EMBEDDING_DEVICE", "cpu")
    # 云端 Embedding 优先开关：auto（有 Key 走云端，无 Key 走本地）| cloud | local
    EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "auto").strip().lower()
    EMBEDDING_API_BASE = os.getenv("EMBEDDING_API_BASE", "https://api.siliconflow.cn/v1").strip()
    EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", "").strip()
    EMBEDDING_API_MODEL = os.getenv("EMBEDDING_API_MODEL", "BAAI/bge-m3").strip()
    EMBEDDING_API_TIMEOUT = float(os.getenv("EMBEDDING_API_TIMEOUT", "20"))

    LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
    LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-chat")

    # ---- LangChain 网关：重试 / 熔断 / 主备模型切换 ----
    LLM_FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", "")
    LLM_FALLBACK_BASE_URL = os.getenv("LLM_FALLBACK_BASE_URL", "")
    LLM_FALLBACK_API_KEY = os.getenv("LLM_FALLBACK_API_KEY", "")
    LLM_MAX_RETRIES = max(0, int(os.getenv("LLM_MAX_RETRIES", "2")))
    LLM_RETRY_BASE_DELAY = float(os.getenv("LLM_RETRY_BASE_DELAY", "0.6"))
    LLM_CIRCUIT_THRESHOLD = max(1, int(os.getenv("LLM_CIRCUIT_THRESHOLD", "3")))
    LLM_CIRCUIT_COOLDOWN = float(os.getenv("LLM_CIRCUIT_COOLDOWN", "30.0"))

    # ---- RAG 精排 / 语义缓存 / 长对话摘要 / LangGraph 开关 ----
    RAG_USE_RERANK = os.getenv("RAG_USE_RERANK", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }
    RAG_RERANK_MODEL_PATH = os.getenv(
        "RAG_RERANK_MODEL_PATH", "./models/bge-reranker-large"
    )
    RAG_SEMANTIC_CACHE_ENABLED = os.getenv("RAG_SEMANTIC_CACHE_ENABLED", "true").strip().lower() in {
        "1", "true", "yes", "on"
    }
    RAG_SEMANTIC_CACHE_THRESHOLD = float(os.getenv("RAG_SEMANTIC_CACHE_THRESHOLD", "0.95"))
    RAG_SEMANTIC_CACHE_TTL = int(os.getenv("RAG_SEMANTIC_CACHE_TTL", "3600"))
    CHAT_RECENT_WINDOW = max(2, int(os.getenv("CHAT_RECENT_WINDOW", "6")))
    CHAT_SUMMARY_TRIGGER = max(4, int(os.getenv("CHAT_SUMMARY_TRIGGER", "6")))
    AGENT_USE_LANGGRAPH = os.getenv("AGENT_USE_LANGGRAPH", "true").strip().lower() in {
        "1", "true", "yes", "on"
    }
    POSTGRES_CHECKPOINT_URI = os.getenv("POSTGRES_CHECKPOINT_URI", "").strip()

    # ---- 本地 INT8 ONNX 轻量意图路由器（L0 规则 → L1 ONNX → L2 门控）----
    INTENT_ROUTER_ENABLED = os.getenv("INTENT_ROUTER_ENABLED", "true").strip().lower() in {
        "1", "true", "yes", "on"
    }
    INTENT_ROUTER_CUSTOMER_DIR = os.getenv("INTENT_ROUTER_CUSTOMER_DIR", "").strip()
    INTENT_ROUTER_OPS_DIR = os.getenv("INTENT_ROUTER_OPS_DIR", "").strip()
    INTENT_ROUTER_CONFIDENCE_THRESHOLD = float(os.getenv("INTENT_ROUTER_CONFIDENCE_THRESHOLD", "0.72"))

    # ---- 统一对象存储 OSS (local | s3；支持阿里云 OSS / 七牛云 Kodo / MinIO 预签名直传) ----
    STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local").strip().lower()
    OSS_ENDPOINT = os.getenv("OSS_ENDPOINT", "").strip()
    OSS_PUBLIC_BASE_URL = os.getenv("OSS_PUBLIC_BASE_URL", "").strip()
    OSS_BUCKET = os.getenv("OSS_BUCKET", "yunji-media").strip()
    OSS_REGION = os.getenv("OSS_REGION", "cn-shanghai").strip()
    OSS_ACCESS_KEY = os.getenv("OSS_ACCESS_KEY", "").strip()
    OSS_SECRET_KEY = os.getenv("OSS_SECRET_KEY", "").strip()

    # ---- Redis 缓存/异步任务队列 & 微服务通信治理 ----
    REDIS_URL = os.getenv("REDIS_URL", "").strip()
    INTERNAL_SERVICE_SECRET = os.getenv("INTERNAL_SERVICE_SECRET", "").strip()
    AI_SERVICE_URL = os.getenv("AI_SERVICE_URL", "").strip()
    BIZ_SERVICE_URL = os.getenv("BIZ_SERVICE_URL", "http://127.0.0.1:3000").strip()

    # 人工坐席：共享口令。留空时坐席功能关闭，接口返回 503，不敞开权限。
    AGENT_PASSWORD = os.getenv("AGENT_PASSWORD", "")
    AGENT_TOKEN_TTL_HOURS = int(os.getenv("AGENT_TOKEN_TTL_HOURS", "12"))
    AGENT_NAME = os.getenv("AGENT_NAME", "人工客服")
    # 演示用一键坐席登录：开启后小程序客服端无需口令即可换取同类签名令牌。
    # 默认开启是为了本机演示；公网部署请显式设为 false 并走口令登录。
    AGENT_QUICK_LOGIN = os.getenv("AGENT_QUICK_LOGIN", "true").strip().lower() in {
        "1", "true", "yes", "on"
    }
    LLM_API_KEY = os.getenv("LLM_API_KEY", "")

    # ---- 视觉通道 ----
    # 视觉模型可能不在文本供应商那里（例：文本 DeepSeek 无视觉，视觉走智谱）。
    # 所以给视觉单独的 BASE_URL / API_KEY，留空则回落 LLM_*（同供应商场景零改动）。
    LLM_VISION_MODEL = os.getenv("LLM_VISION_MODEL", "")
    VISION_BASE_URL = os.getenv("VISION_BASE_URL", "")
    VISION_API_KEY = os.getenv("VISION_API_KEY", "")

    # ---- Google Flow CLI（Nano Banana 3 / 2.1 海报 + Omni 1.2 / Veo 3.1 真人原生口播视频）----
    GFLOW_BIN = os.getenv("GFLOW_BIN", "gflow").strip()
    GFLOW_PROFILE = os.getenv("GFLOW_PROFILE", "").strip()
    GFLOW_PROJECT_ID = os.getenv("GFLOW_PROJECT_ID", "").strip()
    GFLOW_IMAGE_MODEL = os.getenv("GFLOW_IMAGE_MODEL", "nano3").strip()
    GFLOW_VIDEO_MODEL = os.getenv("GFLOW_VIDEO_MODEL", "omni-1.2").strip()

    # ---- 多引擎海报生图通道（支持 Google Flow / 魔搭社区 / 阿里云千问 / 硅基流动）----
    # IMAGE_PROVIDER: auto | google_flow | modelscope | dashscope | siliconflow | zhipu | google
    IMAGE_PROVIDER = os.getenv("IMAGE_PROVIDER", "auto").strip().lower()
    # 魔搭社区 ModelScope API-Inference（支持参考图锁实物）
    MODELSCOPE_API_KEY = os.getenv("MODELSCOPE_API_KEY", "").strip()
    MODELSCOPE_BASE_URL = os.getenv(
        "MODELSCOPE_BASE_URL", "https://api-inference.modelscope.cn/v1"
    ).strip()
    MODELSCOPE_IMAGE_MODEL = os.getenv("MODELSCOPE_IMAGE_MODEL", "Qwen/Qwen-Image-Edit").strip()
    MODELSCOPE_T2I_MODEL = os.getenv("MODELSCOPE_T2I_MODEL", "Qwen/Qwen-Image").strip()
    # 阿里云千问原生图像编辑/生图（直接复用 DASHSCOPE_API_KEY + DASHSCOPE_BASE_URL，零额外配置）
    # 千问平台最新图文一体模型：qwen-image-2.0（推荐）| qwen-image-2.0-pro | qwen-image-3.0 | wan2.7-image
    DASHSCOPE_IMAGE_MODEL = os.getenv("DASHSCOPE_IMAGE_MODEL", "qwen-image-2.0").strip()
    DASHSCOPE_T2I_MODEL = os.getenv("DASHSCOPE_T2I_MODEL", "qwen-image-2.0").strip()
    IMAGE_BASE_URL = os.getenv(
        "IMAGE_BASE_URL", "https://open.bigmodel.cn/api/paas/v4"
    )
    IMAGE_MODEL = os.getenv("IMAGE_MODEL", "cogview-3-flash")
    IMAGE_API_KEY = os.getenv("IMAGE_API_KEY", "")
    IMAGE_TIMEOUT = float(os.getenv("IMAGE_TIMEOUT", "90"))

    # 硅基流动（SiliconFlow）参考图编辑通道（Qwen/Qwen-Image-Edit，支持传商品实拍图锁死颜色与外观）
    # Key 留空时自动复用 EMBEDDING_API_KEY（同为硅基流动账号，零额外配置）
    SILICONFLOW_IMAGE_BASE_URL = os.getenv("SILICONFLOW_IMAGE_BASE_URL", "").strip()
    SILICONFLOW_IMAGE_MODEL = os.getenv("SILICONFLOW_IMAGE_MODEL", "Qwen/Qwen-Image-Edit").strip()
    SILICONFLOW_IMAGE_API_KEY = os.getenv("SILICONFLOW_IMAGE_API_KEY", "").strip()

    # ---- 视频生成通道（多引擎：阿里云百炼/千问 通义万相 + 智谱免费 CogVideoX + Google Gemini / Veo）----
    # VIDEO_PROVIDER: auto（优先已配置的百炼通义万相，其次已绑结算 Google，否则智谱免费）| dashscope | google | google_veo | zhipu
    VIDEO_PROVIDER = os.getenv("VIDEO_PROVIDER", "auto").strip().lower()

    # 阿里云百炼 / 千问 AI 平台（通义万相 Wan2.6 / Wan2.2 / Wan3.0，按量付费零大额充值门槛）
    # 华北2（北京）千问平台按量付费地址：https://cn-beijing.maas.qianwenaiapi.com/api/v1
    # 传统百炼地址也可填：https://dashscope.aliyuncs.com/api/v1
    DASHSCOPE_API_KEY = os.getenv("DASHSCOPE_API_KEY", "").strip()
    DASHSCOPE_BASE_URL = os.getenv(
        "DASHSCOPE_BASE_URL", "https://cn-beijing.maas.qianwenaiapi.com/api/v1"
    ).strip()
    DASHSCOPE_VIDEO_MODEL = os.getenv("DASHSCOPE_VIDEO_MODEL", "wan2.7-r2v").strip()
    DASHSCOPE_VIDEO_RESOLUTION = os.getenv("DASHSCOPE_VIDEO_RESOLUTION", "720P").strip()
    # 阿里云千问新一代免费试用旗舰多模态大脑（用于看商品图写 15s 商业大片剧本与对话微调）
    DASHSCOPE_LLM_MODEL = os.getenv("DASHSCOPE_LLM_MODEL", "qwen4-max").strip()

    # Google Gemini API（Interactions API：视频 gemini-omni-1.2-flash / 海报 gemini-nano-banana-2.1）
    # 未绑定结算的 Free Tier 对生图/生视频配额为 0；绑定结算后设 GEMINI_BILLING_ENABLED=true 即可启用切换
    GEMINI_BILLING_ENABLED = os.getenv("GEMINI_BILLING_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    GEMINI_BASE_URL = os.getenv(
        "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com"
    )
    GEMINI_VIDEO_MODEL = os.getenv("GEMINI_VIDEO_MODEL", "gemini-omni-1.2-flash")
    GEMINI_VIDEO_RESOLUTION = os.getenv("GEMINI_VIDEO_RESOLUTION", "360p")
    GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-nano-banana-2.1")
    GEMINI_FREE_TEXT_MODEL = os.getenv("GEMINI_FREE_TEXT_MODEL", "gemini-2.5-flash-lite")
    GOOGLE_VEO_MODEL = os.getenv("GOOGLE_VEO_MODEL", "veo-3.1-fast-generate-001")

    # 智谱 CogVideoX 异步任务接口（保留作为兜底或低成本通道）
    VIDEO_BASE_URL = os.getenv(
        "VIDEO_BASE_URL", "https://open.bigmodel.cn/api/paas/v4"
    )
    VIDEO_MODEL = os.getenv("VIDEO_MODEL", "")
    VIDEO_API_KEY = os.getenv("VIDEO_API_KEY", "")
    VIDEO_SIZE = os.getenv("VIDEO_SIZE", "720x1280")
    VIDEO_FPS = int(os.getenv("VIDEO_FPS", "30"))
    VIDEO_QUALITY = os.getenv("VIDEO_QUALITY", "speed")

    # 通用视频生成控制：代理 / 并发 / 超时 / 轮询
    VIDEO_PROXY = os.getenv("VIDEO_PROXY", "")
    VIDEO_CONCURRENCY = max(1, int(os.getenv("VIDEO_CONCURRENCY", "2")))
    # 单镜最长等待。原先 900 秒意味着「某一镜卡住就要干等 15 分钟才认输」，
    # 整片 5 镜最坏要等 75 分钟，用户看到的就是一直停在某个百分比。
    # 实测正常一镜 40–120 秒，300 秒足够；超过即判定失败并退回商品图。
    VIDEO_TIMEOUT = float(os.getenv("VIDEO_TIMEOUT", "300"))
    VIDEO_POLL_INTERVAL = float(os.getenv("VIDEO_POLL_INTERVAL", "5"))

    FFMPEG_PATH = os.getenv("FFMPEG_PATH", "ffmpeg")
    TTS_VOICE = os.getenv("TTS_VOICE", "zh-CN-XiaoxiaoNeural")

    # ---- 拼多多开放平台（商品采集）----
    # 申请：https://open.pinduoduo.com → 创建应用 → 拿 client_id / client_secret
    # 只有这两个都填了才走官方 API；不填则自动降级到「链接解析」通道。
    PDD_API_BASE = os.getenv("PDD_API_BASE", "https://gw-api.pinduoduo.com/api/router")
    PDD_CLIENT_ID = os.getenv("PDD_CLIENT_ID", "")
    PDD_CLIENT_SECRET = os.getenv("PDD_CLIENT_SECRET", "")
    # 推广位 ID（多多客推广链接用，采集本身不强制；填了就带上）
    PDD_PID = os.getenv("PDD_PID", "")
    PDD_TIMEOUT = float(os.getenv("PDD_TIMEOUT", "15"))

    # ---- 微信小程序 / 微信支付 v3 ----
    # 小程序凭据：wx.login 拿 code → 服务端换 openid（JSAPI 支付必需）
    WX_APPID = os.getenv("WX_APPID", "")
    WX_APP_SECRET = os.getenv("WX_APP_SECRET", "")
    WXPAY_MCHID = os.getenv("WXPAY_MCHID", "")
    # APIv3 密钥（32 位），回调报文用它做 AES-256-GCM 解密
    WXPAY_API_V3_KEY = os.getenv("WXPAY_API_V3_KEY", "")
    # 商户 API 证书序列号（不是证书内容）
    WXPAY_CERT_SERIAL = os.getenv("WXPAY_CERT_SERIAL", "")
    # 商户私钥 apiclient_key.pem 路径（相对路径按 server/ 解析）
    WXPAY_PRIVATE_KEY_PATH = os.getenv("WXPAY_PRIVATE_KEY_PATH", "")
    # 回调验签：新版用「微信支付公钥」（+ 公钥ID），老版用平台证书。二者填一个即可。
    WXPAY_PUBLIC_KEY_PATH = os.getenv("WXPAY_PUBLIC_KEY_PATH", "")
    WXPAY_PUBLIC_KEY_ID = os.getenv("WXPAY_PUBLIC_KEY_ID", "")
    WXPAY_PLATFORM_CERT_PATH = os.getenv("WXPAY_PLATFORM_CERT_PATH", "")
    # 支付结果回调地址，必须是公网 https；本机调试可留空（留空则不接受回调）
    WXPAY_NOTIFY_URL = os.getenv("WXPAY_NOTIFY_URL", "")
    WXPAY_API_BASE = os.getenv("WXPAY_API_BASE", "https://api.mch.weixin.qq.com")
    WXPAY_TIMEOUT = float(os.getenv("WXPAY_TIMEOUT", "15"))
    # 待付款订单超时时长（分钟）：仅用于前端倒计时提示与本地关单，不越权调微信
    PAY_TTL_MINUTES = int(os.getenv("PAY_TTL_MINUTES", "30"))

    DATA_DIR = BASE_DIR / "data"
    MEDIA_DIR = DATA_DIR / "media"
    UPLOAD_DIR = DATA_DIR / "uploads"
    BGM_DIR = DATA_DIR / "bgm"

    MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "10"))
    ALLOWED_IMAGE_TYPES = (
        "image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp",
    )

    @property
    def db_url(self) -> str:
        return (
            f"mysql+pymysql://{self.DB_USER}:{self.DB_PASSWORD}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}?charset=utf8mb4"
        )

    @property
    def llm_configured(self) -> bool:
        return bool(self.LLM_API_KEY)

    @property
    def llm_fallback_base_url(self) -> str:
        return (self.LLM_FALLBACK_BASE_URL or self.LLM_BASE_URL).rstrip("/")

    @property
    def llm_fallback_api_key(self) -> str:
        if self.LLM_FALLBACK_API_KEY:
            return self.LLM_FALLBACK_API_KEY
        if not self.LLM_FALLBACK_BASE_URL:
            return self.LLM_API_KEY
        return ""

    @property
    def llm_fallback_configured(self) -> bool:
        return bool(self.LLM_FALLBACK_MODEL and self.llm_fallback_api_key)

    @property
    def agent_configured(self) -> bool:
        return bool(self.AGENT_PASSWORD)

    @property
    def agent_quick_login_enabled(self) -> bool:
        return self.agent_configured and bool(self.AGENT_QUICK_LOGIN)

    @property
    def vision_base_url(self) -> str:
        return (self.VISION_BASE_URL or self.LLM_BASE_URL).rstrip("/")

    @property
    def vision_api_key(self) -> str:
        if self.VISION_API_KEY:
            return self.VISION_API_KEY
        # 只有「未指定独立端点」时才复用文本密钥；
        # 一旦显式指定了别的厂商端点，就不能拿文本 key 去打，否则必然 401。
        if not self.VISION_BASE_URL:
            return self.LLM_API_KEY
        return ""

    @property
    def vision_configured(self) -> bool:
        return bool(self.LLM_VISION_MODEL and self.vision_api_key)

    @property
    def gemini_base_url(self) -> str:
        return (self.GEMINI_BASE_URL or "https://generativelanguage.googleapis.com").rstrip("/")

    @property
    def gemini_api_key(self) -> str:
        if self.GEMINI_API_KEY:
            return self.GEMINI_API_KEY
        if self.VIDEO_PROVIDER in {"google", "google_veo"} and self.VIDEO_API_KEY:
            return self.VIDEO_API_KEY
        return ""

    @property
    def google_video_configured(self) -> bool:
        return bool(self.gemini_api_key and self.GEMINI_VIDEO_MODEL)

    @property
    def google_veo_configured(self) -> bool:
        return bool(self.gemini_api_key and self.GOOGLE_VEO_MODEL)

    @property
    def google_image_configured(self) -> bool:
        return bool(self.gemini_api_key and self.GEMINI_IMAGE_MODEL)

    @property
    def image_base_url(self) -> str:
        return (self.IMAGE_BASE_URL or self.VIDEO_BASE_URL).rstrip("/")

    @property
    def zhipu_image_api_key(self) -> str:
        return self.IMAGE_API_KEY or self.VIDEO_API_KEY or self.VISION_API_KEY

    @property
    def zhipu_image_configured(self) -> bool:
        return bool(self.IMAGE_MODEL and self.zhipu_image_api_key)

    @property
    def siliconflow_image_base_url(self) -> str:
        return (self.SILICONFLOW_IMAGE_BASE_URL or self.EMBEDDING_API_BASE or "https://api.siliconflow.cn/v1").rstrip("/")

    @property
    def siliconflow_image_api_key(self) -> str:
        if self.SILICONFLOW_IMAGE_API_KEY:
            return self.SILICONFLOW_IMAGE_API_KEY
        if "siliconflow" in self.siliconflow_image_base_url.lower():
            return self.EMBEDDING_API_KEY
        return ""

    @property
    def siliconflow_image_configured(self) -> bool:
        return bool(self.SILICONFLOW_IMAGE_MODEL and self.siliconflow_image_api_key)

    @property
    def modelscope_image_configured(self) -> bool:
        return bool(self.MODELSCOPE_API_KEY and self.MODELSCOPE_IMAGE_MODEL)

    @property
    def dashscope_image_configured(self) -> bool:
        return bool(self.DASHSCOPE_API_KEY and self.DASHSCOPE_IMAGE_MODEL)

    @property
    def dashscope_llm_configured(self) -> bool:
        return bool(self.DASHSCOPE_API_KEY and self.DASHSCOPE_LLM_MODEL)

    @property
    def gflow_configured(self) -> bool:
        return bool(shutil.which(self.GFLOW_BIN or "gflow"))

    @property
    def active_image_provider(self) -> str:
        explicit = (self.IMAGE_PROVIDER or "auto").strip().lower()
        if explicit in {"google_flow", "modelscope", "dashscope", "siliconflow", "zhipu", "google"}:
            return explicit
        if self.modelscope_image_configured:
            return "modelscope"
        if self.dashscope_image_configured:
            return "dashscope"
        if self.siliconflow_image_configured:
            return "siliconflow"
        if self.zhipu_image_configured:
            return "zhipu"
        if self.google_image_configured:
            return "google"
        if self.gflow_configured:
            return "google_flow"
        return "google_flow"

    @property
    def active_image_model(self) -> str:
        if self.active_image_provider == "google_flow":
            return self.GFLOW_IMAGE_MODEL or "nano3"
        if self.active_image_provider == "modelscope":
            return self.MODELSCOPE_IMAGE_MODEL
        if self.active_image_provider == "dashscope":
            return self.DASHSCOPE_IMAGE_MODEL
        if self.active_image_provider == "google":
            return self.GEMINI_IMAGE_MODEL
        if self.active_image_provider == "siliconflow":
            return self.SILICONFLOW_IMAGE_MODEL
        return self.IMAGE_MODEL

    @property
    def image_configured(self) -> bool:
        p = (self.IMAGE_PROVIDER or "auto").strip().lower()
        if p == "google_flow":
            return self.gflow_configured
        if p == "modelscope":
            return self.modelscope_image_configured
        if p == "dashscope":
            return self.dashscope_image_configured
        if p == "siliconflow":
            return self.siliconflow_image_configured
        if p == "zhipu":
            return self.zhipu_image_configured
        if p == "google":
            return self.google_image_configured
        return (
            self.gflow_configured
            or self.modelscope_image_configured
            or self.dashscope_image_configured
            or self.siliconflow_image_configured
            or self.zhipu_image_configured
            or self.google_image_configured
        )

    @property
    def video_base_url(self) -> str:
        return self.VIDEO_BASE_URL.rstrip("/")

    @property
    def zhipu_video_api_key(self) -> str:
        # 视觉与视频常在同一家（智谱），填一次 VISION_API_KEY 即可复用
        return self.VIDEO_API_KEY or self.VISION_API_KEY

    @property
    def zhipu_video_configured(self) -> bool:
        return bool(self.VIDEO_MODEL and self.zhipu_video_api_key)

    @property
    def dashscope_base_url(self) -> str:
        raw = (self.DASHSCOPE_BASE_URL or "https://cn-beijing.maas.qianwenaiapi.com/api/v1").strip().rstrip("/")
        if raw.endswith("/compatible-mode/v1"):
            raw = raw[: -len("/compatible-mode/v1")] + "/api/v1"
        elif not raw.endswith("/api/v1"):
            raw = raw + "/api/v1"
        return raw

    @property
    def dashscope_video_configured(self) -> bool:
        return bool(self.DASHSCOPE_API_KEY and self.DASHSCOPE_VIDEO_MODEL)

    @property
    def video_api_key(self) -> str:
        if self.active_video_provider == "dashscope":
            return self.DASHSCOPE_API_KEY
        if self.active_video_provider in {"google", "google_veo"}:
            return self.gemini_api_key
        return self.zhipu_video_api_key

    @property
    def active_video_provider(self) -> str:
        explicit = (self.VIDEO_PROVIDER or "auto").strip().lower()
        if explicit in {"google_flow", "dashscope", "google", "google_veo", "zhipu"}:
            return explicit
        if self.dashscope_video_configured:
            return "dashscope"
        if self.google_video_configured and self.GEMINI_BILLING_ENABLED:
            return "google"
        if self.zhipu_video_configured:
            return "zhipu"
        if self.google_video_configured:
            return "google"
        if self.gflow_configured:
            return "google_flow"
        return "zhipu"

    @property
    def active_video_model(self) -> str:
        p = self.active_video_provider
        if p == "google_flow":
            return self.GFLOW_VIDEO_MODEL or "omni-1.2"
        if p == "dashscope":
            return self.DASHSCOPE_VIDEO_MODEL
        if p == "google":
            return self.GEMINI_VIDEO_MODEL
        if p == "google_veo":
            return self.GOOGLE_VEO_MODEL
        return self.VIDEO_MODEL

    @property
    def video_configured(self) -> bool:
        p = (self.VIDEO_PROVIDER or "auto").strip().lower()
        if p == "google_flow":
            return self.gflow_configured
        if p == "dashscope":
            return self.dashscope_video_configured
        if p == "google":
            return self.google_video_configured
        if p == "google_veo":
            return self.google_veo_configured
        if p == "zhipu":
            return self.zhipu_video_configured
        return (
            self.gflow_configured
            or self.dashscope_video_configured
            or self.google_video_configured
            or self.zhipu_video_configured
        )

    # ---- 拼多多 ----
    @property
    def pdd_configured(self) -> bool:
        return bool(self.PDD_CLIENT_ID and self.PDD_CLIENT_SECRET)

    # ---- 微信支付 ----
    def _resolve(self, p: str) -> Path | None:
        """相对路径按 server/ 解析，绝对路径原样用；不存在返回 None。"""
        if not p:
            return None
        path = Path(p)
        if not path.is_absolute():
            path = BASE_DIR / path
        return path if path.exists() else None

    @property
    def wxpay_private_key_file(self) -> Path | None:
        return self._resolve(self.WXPAY_PRIVATE_KEY_PATH)

    @property
    def wxpay_verify_file(self) -> Path | None:
        """回调验签用的公钥/平台证书文件。"""
        return self._resolve(self.WXPAY_PUBLIC_KEY_PATH) or self._resolve(
            self.WXPAY_PLATFORM_CERT_PATH
        )

    @property
    def wxpay_configured(self) -> bool:
        """四个硬条件：商户号 / 证书序列号 / 私钥 / APIv3 密钥。"""
        return bool(
            self.WXPAY_MCHID
            and self.WXPAY_CERT_SERIAL
            and self.wxpay_private_key_file
            and len(self.WXPAY_API_V3_KEY) == 32
        )

    @property
    def wx_login_configured(self) -> bool:
        return bool(self.WX_APPID and self.WX_APP_SECRET)

    @property
    def pay_mode(self) -> str:
        """wxpay = 真实微信支付；mock = 演示支付（绝不伪造真实交易）。"""
        return "wxpay" if self.wxpay_configured else "mock"

    @property
    def pay_blockers(self) -> list[str]:
        """缺什么就说什么，前端直接展示，避免「点了没反应」。"""
        miss = []
        if not self.WXPAY_MCHID:
            miss.append("WXPAY_MCHID（商户号）")
        if not self.WXPAY_CERT_SERIAL:
            miss.append("WXPAY_CERT_SERIAL（商户证书序列号）")
        if not self.wxpay_private_key_file:
            miss.append("WXPAY_PRIVATE_KEY_PATH（apiclient_key.pem，文件不存在或未填）")
        if len(self.WXPAY_API_V3_KEY) != 32:
            miss.append("WXPAY_API_V3_KEY（必须 32 位）")
        if not self.WX_APPID:
            miss.append("WX_APPID（小程序 AppID）")
        if not self.WX_APP_SECRET:
            miss.append("WX_APP_SECRET（小程序 AppSecret）")
        return miss


settings = Settings()
settings.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
settings.BGM_DIR.mkdir(parents=True, exist_ok=True)
