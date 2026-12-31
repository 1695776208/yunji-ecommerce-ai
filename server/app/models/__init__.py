"""SQLAlchemy 模型：字段与前端的 src/types/index.ts 严格对齐，Mock 与真实可无缝切换。

MySQL 5.7 兼容：结构化数组用 Text 存 JSON 字符串（JSON 类型在旧版本行为不一致，统一 Text + 应用层 json）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class Product(Base):
    __tablename__ = "products"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    image: Mapped[str] = mapped_column(String(512), default="")
    platform: Mapped[str] = mapped_column(String(32), default="拼多多", index=True)
    price: Mapped[float] = mapped_column(Float, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0)
    stock: Mapped[int] = mapped_column(Integer, default=0)
    sales: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="在售", index=True)
    source: Mapped[str] = mapped_column(String(32), default="手动录入")
    description: Mapped[str] = mapped_column(String(1024), default="")
    # —— 1688 / 外部货源导入 ——
    # 外部平台唯一键（如 1688 产品ID），用于重复导入时判重，避免同一商品被建多次
    external_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    source_url: Mapped[str] = mapped_column(String(512), default="")
    supplier: Mapped[str] = mapped_column(String(128), default="")
    # 原始表里无法映射到固定列的字段，统一留档为 JSON，绝不丢弃也不编造
    extra: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # 导入批次号：用于「撤销本次导入」
    import_batch: Mapped[str] = mapped_column(String(64), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class KnowledgeAsset(Base):
    __tablename__ = "knowledge_assets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    platform: Mapped[str] = mapped_column(String(32), index=True)
    format: Mapped[str] = mapped_column(String(32), index=True)
    industry: Mapped[str] = mapped_column(String(64), default="")
    score: Mapped[float] = mapped_column(Float, default=0)
    content: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[str] = mapped_column(Text, default="[]")  # JSON array
    status: Mapped[str] = mapped_column(String(16), default="未索引", index=True)
    indexed_at: Mapped[str] = mapped_column(String(40), default="")
    chunks_count: Mapped[int] = mapped_column(Integer, default=0)
    error_msg: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    chunks: Mapped[list["KnowledgeChunk"]] = relationship(
        back_populates="asset", cascade="all, delete-orphan"
    )


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    asset_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_assets.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text, default="")
    milvus_id: Mapped[int] = mapped_column(BigInteger, default=0, index=True)

    asset: Mapped[KnowledgeAsset] = relationship(back_populates="chunks")


class Storyboard(Base):
    __tablename__ = "storyboards"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(64), default="")
    product_title: Mapped[str] = mapped_column(String(255), default="")
    cover: Mapped[str] = mapped_column(String(512), default="")
    status: Mapped[str] = mapped_column(String(32), default="草稿", index=True)
    facts: Mapped[str] = mapped_column(Text, default="[]")  # 简报原话 JSON [{id,text}]
    notices: Mapped[str] = mapped_column(Text, default="[]")
    ratio: Mapped[str] = mapped_column(String(16), default="9:16")
    voice: Mapped[str] = mapped_column(String(64), default="zh-CN-XiaoxiaoNeural")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    shots: Mapped[list["StoryboardShot"]] = relationship(
        back_populates="storyboard",
        cascade="all, delete-orphan",
        order_by="StoryboardShot.seq",
    )


class StoryboardShot(Base):
    __tablename__ = "storyboard_shots"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    storyboard_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("storyboards.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer, default=0)
    start: Mapped[float] = mapped_column(Float, default=0)      # 秒，精确到 0.1
    duration: Mapped[float] = mapped_column(Float, default=3)   # 秒
    visual: Mapped[str] = mapped_column(Text, default="")
    image: Mapped[str] = mapped_column(String(512), default="")
    narration: Mapped[str] = mapped_column(Text, default="")
    caption: Mapped[str] = mapped_column(Text, default="")
    camera: Mapped[str] = mapped_column(String(16), default="中景")
    transition: Mapped[str] = mapped_column(String(16), default="无")
    shot_type: Mapped[str] = mapped_column(String(32), default="image")
    params: Mapped[str] = mapped_column(Text, default="{}")      # JSON

    storyboard: Mapped[Storyboard] = relationship(back_populates="shots")


class VideoTask(Base):
    __tablename__ = "video_tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    storyboard_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_title: Mapped[str] = mapped_column(String(255), default="")
    cover: Mapped[str] = mapped_column(String(512), default="")
    status: Mapped[str] = mapped_column(String(32), default="草稿", index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    duration: Mapped[float] = mapped_column(Float, default=0)
    output_path: Mapped[str] = mapped_column(String(512), default="")
    error_msg: Mapped[str] = mapped_column(String(512), default="")
    # 生成过程中的实时说明（「正在生成第 2/5 镜」这类），与 error_msg 分开：
    # error_msg 只在结束时写错误，混用会互相覆盖，用户就看不到卡在哪一镜了。
    note: Mapped[str] = mapped_column(String(255), default="")
    # 画面来源：ai = 逐镜调视频模型生成真实画面；image = 商品图 + 运镜（降级）
    # 历史行没有这个字段，默认空串表示「未知」，不冒充 image，也不冒充 ai。
    render_mode: Mapped[str] = mapped_column(String(16), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class PosterAsset(Base):
    """AI 免费生成的商品/分镜海报图资产（落盘本地 /uploads/poster-*.png，可派发到分镜镜头）。"""

    __tablename__ = "poster_assets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    storyboard_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)
    role: Mapped[str] = mapped_column(String(32), default="海报")
    camera: Mapped[str] = mapped_column(String(16), default="中景")
    title: Mapped[str] = mapped_column(String(128), default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    image_url: Mapped[str] = mapped_column(String(512), default="")
    ratio: Mapped[str] = mapped_column(String(16), default="9:16")
    provider: Mapped[str] = mapped_column(String(32), default="zhipu")
    model: Mapped[str] = mapped_column(String(64), default="cogview-3-flash")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MiniProgramShowcase(Base):
    """爆款 AI 海报/视频一键同步至微信小程序的橱窗挂载表。"""

    __tablename__ = "miniprogram_showcases"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    media_type: Mapped[str] = mapped_column(String(16), default="poster", index=True)  # poster / video
    source_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_title: Mapped[str] = mapped_column(String(255), default="")
    title: Mapped[str] = mapped_column(String(128), default="")
    media_url: Mapped[str] = mapped_column(String(512), default="")
    cover_url: Mapped[str] = mapped_column(String(512), default="")
    placement: Mapped[str] = mapped_column(String(32), default="home_feed", index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    status: Mapped[str] = mapped_column(String(16), default="已上架", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer: Mapped[str] = mapped_column(String(128), default="")
    product: Mapped[str] = mapped_column(String(255), default="")
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    qty: Mapped[int] = mapped_column(Integer, default=1)
    amount: Mapped[float] = mapped_column(Float, default=0)
    status: Mapped[str] = mapped_column(String(16), default="待付款", index=True)
    logistics: Mapped[str] = mapped_column(String(512), default="")
    # 来源渠道：种子 / 后台 / 小程序 / H5 —— 用于回答「这笔订单是怎么来的」
    channel: Mapped[str] = mapped_column(String(16), default="后台", index=True)
    # —— 小程序下单扩展 ——
    client_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    # 下单时的收货地址快照：地址事后被改/删，订单里的记录也不能变
    address: Mapped[str] = mapped_column(Text, default="")   # JSON
    remark: Mapped[str] = mapped_column(String(255), default="")
    # 多商品订单的明细 JSON；单商品订单这里只有一条
    items: Mapped[str] = mapped_column(Text, default="[]")
    # 售后原因：客服代提退款时记的顾客说法，用于复盘；不填就是空
    refund_reason: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ChatConversation(Base):
    """会话状态机：ai（AI 自动回复）→ waiting（已转人工待接入）→ human（坐席接管中）→ ai/closed。

    一个会话同时只能被一个坐席接管：claim 时用条件 UPDATE 抢锁，避免两个坐席同时回复。
    client_id 是小程序设备级标识（见 app.js），换设备即新会话；接 wx.login 后可换成 openid。
    """
    __tablename__ = "chat_conversations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # == conversation_id
    client_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    status: Mapped[str] = mapped_column(String(16), default="ai", index=True)  # ai/waiting/human/closed
    assignee: Mapped[str] = mapped_column(String(64), default="")  # 接管的坐席标识
    claimed_at: Mapped[str] = mapped_column(String(32), default="")
    released_at: Mapped[str] = mapped_column(String(32), default="")
    handoff_reason: Mapped[str] = mapped_column(String(255), default="")
    last_message: Mapped[str] = mapped_column(String(255), default="")
    last_role: Mapped[str] = mapped_column(String(16), default="")
    unread: Mapped[int] = mapped_column(Integer, default=0)  # 用户未被坐席回复的消息数
    # 坐席给这位顾客写的服务备注（内部可见，不进对话）
    customer_note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    role: Mapped[str] = mapped_column(String(16), default="user")   # user / ai / agent / system
    content: Mapped[str] = mapped_column(Text, default="")
    time: Mapped[str] = mapped_column(String(32), default="")
    sentiment: Mapped[str] = mapped_column(String(8), default="")   # 正向/中性/负向
    # 毫秒时间戳：created_at 只到秒，同一秒内写入的「问-答」两条会乱序显示
    created_ms: Mapped[int] = mapped_column(BigInteger, default=0, index=True)
    # AI 回答的「意图 / 来源 / 引用」说明，持久化后刷新页面仍能看到依据
    # 卡片消息（订单卡 / 地址卡）把整张卡的快照以 JSON 存这里，512 装不下，必须是 TEXT
    meta: Mapped[str] = mapped_column(Text, default="")
    is_read: Mapped[int] = mapped_column(Integer, default=1)  # 0=用户消息待坐席读
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------- 小程序端：收货地址 / 购物车 / 收藏 / 评价 ----------
# 没有接微信登录，所以用小程序本地生成的 clientId 标识用户。
# 这是「设备级标识」，不是 openid；接上 wx.login 后把 client_id 换成 openid 即可。


class Address(Base):
    __tablename__ = "addresses"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    name: Mapped[str] = mapped_column(String(64), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")
    region: Mapped[str] = mapped_column(String(128), default="")   # 省/市/区，拼在一起
    detail: Mapped[str] = mapped_column(String(255), default="")
    tag: Mapped[str] = mapped_column(String(16), default="")       # 家 / 公司 / 学校
    is_default: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CartItem(Base):
    __tablename__ = "cart_items"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    qty: Mapped[int] = mapped_column(Integer, default=1)
    checked: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Favorite(Base):
    __tablename__ = "favorites"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Review(Base):
    __tablename__ = "reviews"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    client_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    nickname: Mapped[str] = mapped_column(String(64), default="")
    rating: Mapped[int] = mapped_column(Integer, default=5)
    content: Mapped[str] = mapped_column(Text, default="")
    # 只有真实下过单的人才能评价：记录订单号，评价与订单绑定，可追溯
    order_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class OpinionItem(Base):
    """舆情条目：一条被分析过的真实评论。

    两个来源：
    - `小程序评价`：reviews 表里真实下单用户写的评价（带订单号，可追溯）
    - `外部导入`：运营从别的手机/平台复制粘贴进来的评论文本（无法验证订单，单独标记）

    `external_ref` 是幂等键：同一条评论重复导入只落一条，不会把统计刷大。
    """

    __tablename__ = "opinion_items"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    external_ref: Mapped[str] = mapped_column(String(64), default="", index=True)
    source: Mapped[str] = mapped_column(String(16), default="外部导入", index=True)
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_title: Mapped[str] = mapped_column(String(255), default="")
    nickname: Mapped[str] = mapped_column(String(64), default="")
    rating: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[str] = mapped_column(Text, default="")
    sentiment: Mapped[str] = mapped_column(String(8), default="中性", index=True)
    # 负向复核：llm=大模型复核过，rule=仅词典/评分规则
    reviewed_by: Mapped[str] = mapped_column(String(16), default="rule")
    topic: Mapped[str] = mapped_column(String(64), default="")
    batch: Mapped[str] = mapped_column(String(64), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class PayRecord(Base):
    """一次支付尝试。

    与订单是一对多：同一笔订单可能因超时/切换支付方式产生多条记录，
    但微信侧 `out_trade_no` 唯一，因此以它为准做幂等。
    """

    __tablename__ = "pay_records"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    out_trade_no: Mapped[str] = mapped_column(String(64), default="", index=True)
    transaction_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    # jsapi / native / mock —— mock 必须能一眼看出来，绝不与真实交易混在一起
    channel: Mapped[str] = mapped_column(String(16), default="jsapi", index=True)
    amount_fen: Mapped[int] = mapped_column(Integer, default=0)
    # 待支付 / 已支付 / 已关闭 / 已退款 / 退款中 / 失败
    status: Mapped[str] = mapped_column(String(16), default="待支付", index=True)
    prepay_id: Mapped[str] = mapped_column(String(128), default="")
    code_url: Mapped[str] = mapped_column(String(512), default="")
    openid: Mapped[str] = mapped_column(String(64), default="")
    client_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    # 失败原因/回调摘要，排查时不靠猜
    note: Mapped[str] = mapped_column(String(255), default="")
    raw: Mapped[str] = mapped_column(Text, default="")
    paid_at: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AcquisitionChannel(Base):
    """多平台自动获客渠道配置（抖音 / 小红书 / 视频号 / 快手 / 微信私域）。

    支持三种接入模式：
    - `preview_sim`：本地预览模式（先用预置数据跑通全链路）
    - `webhook`：通过 Webhook 对接 Dify / n8n / 第三方矩阵分发工具
    - `official_api`：预留官方开放平台 API 接入
    """

    __tablename__ = "acquisition_channels"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(64), default="")
    account_name: Mapped[str] = mapped_column(String(128), default="")
    account_id: Mapped[str] = mapped_column(String(64), default="")
    auth_mode: Mapped[str] = mapped_column(String(32), default="preview_sim")
    webhook_url: Mapped[str] = mapped_column(String(512), default="")
    auto_publish_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_reply_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(32), default="已连接(预览)")
    followers: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str] = mapped_column(String(255), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AcquisitionPost(Base):
    """多平台自动发布任务与单作品获客转化归因。"""

    __tablename__ = "acquisition_posts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(32), index=True)
    channel_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_title: Mapped[str] = mapped_column(String(255), default="")
    media_type: Mapped[str] = mapped_column(String(16), default="video")
    title: Mapped[str] = mapped_column(String(255), default="")
    caption: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[str] = mapped_column(String(255), default="")
    pinned_comment: Mapped[str] = mapped_column(String(512), default="")
    media_url: Mapped[str] = mapped_column(String(512), default="")
    cover_url: Mapped[str] = mapped_column(String(512), default="")
    publish_mode: Mapped[str] = mapped_column(String(32), default="auto_schedule")
    status: Mapped[str] = mapped_column(String(24), default="已发布", index=True)
    scheduled_at: Mapped[str] = mapped_column(String(40), default="")
    published_at: Mapped[str] = mapped_column(String(40), default="")
    external_post_url: Mapped[str] = mapped_column(String(512), default="")
    views: Mapped[int] = mapped_column(Integer, default=0)
    likes: Mapped[int] = mapped_column(Integer, default=0)
    comments_count: Mapped[int] = mapped_column(Integer, default=0)
    leads_count: Mapped[int] = mapped_column(Integer, default=0)
    orders_count: Mapped[int] = mapped_column(Integer, default=0)
    gmv: Mapped[float] = mapped_column(Float, default=0.0)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AcquisitionLead(Base):
    """公域视频评论 / 私信捕获或外部导入的获客线索与 AI 回复记录。"""

    __tablename__ = "acquisition_leads"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(32), index=True)
    post_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    post_title: Mapped[str] = mapped_column(String(255), default="")
    product_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_title: Mapped[str] = mapped_column(String(255), default="")
    customer_name: Mapped[str] = mapped_column(String(64), default="")
    customer_handle: Mapped[str] = mapped_column(String(64), default="")
    source_type: Mapped[str] = mapped_column(String(24), default="视频评论")
    comment_text: Mapped[str] = mapped_column(Text, default="")
    intent_level: Mapped[str] = mapped_column(String(16), default="高意向", index=True)
    intent_tags: Mapped[str] = mapped_column(String(128), default="")
    ai_reply: Mapped[str] = mapped_column(Text, default="")
    reply_style: Mapped[str] = mapped_column(String(24), default="种草解答")
    reply_status: Mapped[str] = mapped_column(String(24), default="待回复", index=True)
    order_amount: Mapped[float] = mapped_column(Float, default=0.0)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

