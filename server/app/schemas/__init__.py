"""Pydantic 契约：字段与前端 src/types/index.ts 一一对应。"""
from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Platform = Literal["拼多多", "1688", "微信公众号", "今日头条", "知乎", "小红书", "抖音"]


class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- 商品 ----------
class ProductOut(ORMBase):
    id: str
    title: str
    image: str
    platform: str
    price: float
    cost: float
    stock: int
    sales: int
    status: str
    source: str
    description: str = ""
    # 外部货源信息（导入来的商品才有值；手动录入为空）
    externalId: str = Field(default="", alias="external_id")
    sourceUrl: str = Field(default="", alias="source_url")
    supplier: str = ""
    importBatch: str = Field(default="", alias="import_batch")


class ProductCreate(BaseModel):
    title: str
    image: str = ""
    platform: str = "拼多多"
    price: float = 0
    cost: float = 0
    stock: int = 0
    sales: int = 0
    status: str = "在售"
    source: str = "手动录入"
    description: str = ""


class ProductUpdate(BaseModel):
    """部分更新：未传的字段不改。"""

    title: str | None = None
    image: str | None = None
    platform: str | None = None
    price: float | None = None
    cost: float | None = None
    stock: int | None = None
    sales: int | None = None
    status: str | None = None
    source: str | None = None
    description: str | None = None


# ---------- 知识库 ----------
class KnowledgeAssetOut(ORMBase):
    id: str
    title: str
    platform: str
    format: str
    industry: str
    score: float
    content: str
    status: str
    indexedAt: str = Field(alias="indexed_at")
    chunks_count: int = 0
    error_msg: str = ""
    tags: list[str] = []

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_validator("tags", mode="before")
    @classmethod
    def _parse_tags(cls, v: Any) -> list[str]:
        """ORM 里 tags 是 JSON 字符串，出参切成数组。"""
        if isinstance(v, str):
            try:
                parsed = json.loads(v or "[]")
                return parsed if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                return []
        return v or []


class KnowledgeAssetCreate(BaseModel):
    title: str
    platform: str = "小红书"
    format: str = "图文笔记"
    industry: str = ""
    score: float = 0
    content: str = ""
    tags: list[str] = []


class RagHitOut(BaseModel):
    assetId: str
    title: str
    excerpt: str
    score: float          # 综合分（向量 0.72 + 关键词 0.28）
    vectorScore: float = 0  # 原始余弦分，门槛只看它，便于排查「为什么没召回」
    platform: str


class RagSearchIn(BaseModel):
    query: str
    topK: int = 5
    platform: str | None = None
    format: str | None = None


# ---------- 分镜 ----------
class ShotOut(ORMBase):
    id: str
    seq: int
    start: float
    duration: float
    visual: str
    image: str = ""
    narration: str
    caption: str
    camera: str
    transition: str
    shot_type: str = Field("image", alias="type")
    params: dict = {}

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_validator("params", mode="before")
    @classmethod
    def _parse_params(cls, v: Any) -> dict:
        if isinstance(v, str):
            try:
                parsed = json.loads(v or "{}")
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}
        return v or {}


class StoryboardOut(ORMBase):
    id: str
    product_id: str
    product_title: str
    cover: str
    status: str
    ratio: str
    voice: str
    status_ok: bool = True
    shots: list[ShotOut] = []


class ShotIn(BaseModel):
    id: str | None = None
    seq: int = 0
    start: float = 0
    duration: float = 3
    visual: str = ""
    image: str = ""
    narration: str = ""
    caption: str = ""
    camera: str = "中景"
    transition: str = "无"
    type: str = "image"
    params: dict = {}


class StoryboardEnsureIn(BaseModel):
    """按商品取分镜：有则返回最近一个，无则按商品事实新建空分镜。"""

    productId: str = ""


class StoryboardIn(BaseModel):
    product_id: str = ""
    product_title: str = ""
    cover: str = ""
    ratio: str = "9:16"
    voice: str = "zh-CN-XiaoxiaoNeural"
    facts: list[dict] = []
    notices: list[str] = []
    shots: list[ShotIn] = []


class ValidateFinding(BaseModel):
    level: Literal["block", "warn"]
    where: str
    problem: str
    fix: str
    field: str = ""


# ---------- 内容工厂 ----------
class ContentGenerateIn(BaseModel):
    productId: str
    platforms: list[str] = ["小红书"]
    images: list[str] = []
    tone: str = "专业种草"


class ContentGenerateOut(BaseModel):
    taskId: str
    status: str
    results: list[dict] = []


# ---------- 免费海报生成 & 分镜派发 ----------
class PosterGenerateIn(BaseModel):
    productId: str = ""
    storyboardId: str = ""
    referenceImage: str = ""
    count: int = 5
    ratio: str = "9:16"
    provider: str = ""
    model: str = ""
    style: str = ""
    autoDispatch: bool = False
    lockRealShots: bool = True
    ecommerceLayout: bool = False
    highlights: list[str] = []
    customSpecs: list[dict] = []


class PosterPlanIn(BaseModel):
    """仅调用免费 Qwen4-Max 看图策划海报方案与提示词（0 生图费用，用户确认后再出图）。"""

    productId: str = ""
    referenceImage: str = ""
    count: int = 3
    ratio: str = "3:4"
    style: str = ""
    ecommerceLayout: bool = True


class PosterCleanRefIn(BaseModel):
    productId: str = ""
    storyboardId: str = ""
    referenceImage: str = ""
    ratio: str = "9:16"
    provider: str = ""
    model: str = ""


class PosterRegenerateIn(BaseModel):
    prompt: str = ""
    ratio: str = ""
    provider: str = ""
    model: str = ""
    syncShots: bool = True
    useRealPhoto: bool = False
    referenceImage: str = ""


class PosterChatEditIn(BaseModel):
    """Nano Banana 式对话改图：普通人直接用大白话告诉 AI 哪里不对。"""

    instruction: str
    ratio: str = ""
    provider: str = ""
    model: str = ""
    useOriginalProduct: bool = False


class ShotChatEditIn(BaseModel):
    """视频工厂单镜对话改写：用大白话直接让 AI 改画面、口播与字幕。"""

    instruction: str


class StoryboardDispatchPostersIn(BaseModel):
    posterIds: list[str] = []
    batchId: str = ""
    mapping: dict[str, str] = {}
    resetAiVideo: bool = True


class ShotGeneratePosterIn(BaseModel):
    prompt: str = ""
    ratio: str = ""
    provider: str = ""
    model: str = ""
    style: str = ""
    resetAiVideo: bool = True


# ---------- 订单 ----------
class OrderOut(ORMBase):
    id: str
    customer: str
    product: str
    product_id: str = ""
    qty: int = 1
    amount: float
    status: str
    logistics: str
    channel: str = "后台"
    createdAt: str = Field(alias="created_at")

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class OrderSubmitIn(BaseModel):
    """下单入参：小程序 / H5 下单端使用。

    `items` 有值时走多商品下单（购物车结算）；为空则回落到单商品 `productId` + `qty`，
    保证老的详情页「立即下单」不用改。
    """

    productId: str = ""
    qty: int = 1
    customer: str = ""
    channel: str = "小程序"
    clientId: str = ""
    addressId: str = ""
    remark: str = ""
    items: list[dict] = []


class OrderStatusIn(BaseModel):
    status: str


# ---------- 小程序端 ----------
class AddressIn(BaseModel):
    name: str = ""
    phone: str = ""
    region: str = ""
    detail: str = ""
    tag: str = ""
    isDefault: bool = False


class OrderAddressIn(BaseModel):
    """顾客自助改地址：归属靠 clientId，状态与格式在服务端校验。"""

    clientId: str = ""
    name: str = ""
    phone: str = ""
    region: str = ""
    detail: str = ""
    syncToBook: bool = False
    conversationId: str = ""


class CartAddIn(BaseModel):
    productId: str
    qty: int = 1


class CartUpdateIn(BaseModel):
    qty: int | None = None
    checked: bool | None = None


class ReviewCreateIn(BaseModel):
    orderId: str
    rating: int = 5
    content: str = ""
    nickname: str = ""


# ---------- 客服 ----------
class ChatMessageOut(ORMBase):
    id: str
    role: str
    content: str
    time: str
    sentiment: str = ""


class ChatSendIn(BaseModel):
    conversationId: str = "default"
    content: str
    # 客户端若知道当前在看哪件商品，带上它，客服才能准确回答库存/价格
    productId: str = ""
    # 小程序/后台带上访客标识，客服才能回答「我的订单发货了吗」这类必须查单的问题
    clientId: str = ""
    orderId: str = ""


# ---------- 人工坐席 ----------
class OpsAskIn(BaseModel):
    question: str
    productId: str = ""


class OpinionImportIn(BaseModel):
    """评论导入：reviews=小程序真实评价，platform=多平台获客评论池，paste=粘贴外部评论文本。"""

    source: str = "reviews"
    text: str = ""
    productId: str = ""
    platform: str = "all"


class AgentLoginIn(BaseModel):
    password: str
    name: str = ""


class AgentQuickLoginIn(BaseModel):
    """演示用一键坐席登录：无需口令，坐席名可选。"""
    name: str = ""


class AgentReplyIn(BaseModel):
    conversationId: str
    content: str


class AgentNoteIn(BaseModel):
    """移交 AI / 结束会话：只需可选说明，不需要回复正文。"""
    conversationId: str
    note: str = ""


class AgentAddressIn(BaseModel):
    """客服代改订单收货地址。conversationId 用来校验「你是不是这个会话的接管坐席」。"""

    conversationId: str
    name: str
    phone: str
    region: str = ""
    detail: str
    syncToBook: bool = False


class AgentShipIn(BaseModel):
    """客服代发货：物流单号留空则由服务端生成。"""

    conversationId: str
    logistics: str = ""


class AgentRemarkIn(BaseModel):
    """客服给订单写备注（内部可见，不发消息打扰顾客）。"""

    conversationId: str
    remark: str = ""


class AgentRefundIn(BaseModel):
    """客服代提退款 / 确认退款到账。reason 只在发起时有效，会被记进订单。"""

    conversationId: str
    reason: str = ""


class AgentCustomerAddressIn(BaseModel):
    """客服代顾客维护地址簿：不带 id 是新增，带 id 是修改。"""

    conversationId: str
    id: str = ""
    name: str = ""
    phone: str = ""
    region: str = ""
    detail: str = ""
    setDefault: bool = False


class AgentCustomerNoteIn(BaseModel):
    """客服给顾客写服务备注（换班交接用，不进对话）。"""

    conversationId: str
    note: str = ""


class AgentAttachOrderIn(BaseModel):
    """客服按订单号把某一单挂进当前会话（支持完整单号或后几位）。"""

    conversationId: str = ""
    orderNo: str


class AgentAddressCardIn(BaseModel):
    """客服推地址卡：订单在路径里，body 只需会话 id。"""

    conversationId: str = ""


class AgentPhoneIn(BaseModel):
    """坐席按手机号查订单 / 核身后把订单关联到当前顾客。"""

    conversationId: str = ""
    phone: str = ""


class OrderClaimIn(BaseModel):
    """顾客用下单手机号找回落在旧账号下的订单。"""

    clientId: str = ""
    phone: str = ""


# ---------- 拼多多采集 ----------
class CollectSearchIn(BaseModel):
    keyword: str
    page: int = 1
    pageSize: int = 20
    sort: int = 0
    withCoupon: bool = False


class CollectLinkIn(BaseModel):
    text: str   # 分享文案 / 短链 / 完整链接 / 纯 goods_id，都吃


class CollectImportItem(BaseModel):
    """一条待导入商品。字段以前端展示过的为准，缺的留空不编造。"""

    goodsId: str = ""
    goodsSign: str = ""
    title: str
    image: str = ""
    price: float = 0          # 采集到的参考价（拼单价），单位元
    normalPrice: float = 0
    salesTip: str = ""
    mall: str = ""
    sourceUrl: str = ""


class CollectImportIn(BaseModel):
    items: list[CollectImportItem]
    markup: float = 0.0       # 售价 = 参考价 × (1 + markup)
    status: str = "下架"
    platform: str = "拼多多"
    stock: int = 0
    onConflict: str = "skip"
    downloadImages: bool = True


# ---------- 支付 ----------
class PrepayIn(BaseModel):
    orderId: str
    clientId: str = ""
    code: str = ""            # wx.login 拿到的 code，有则换 openid 走 JSAPI
    channel: str = "jsapi"    # jsapi（小程序）/ native（PC 扫码）


class MockPayIn(BaseModel):
    orderId: str
    clientId: str = ""


class RefundIn(BaseModel):
    orderId: str
    reason: str = ""


class Envelope(BaseModel):
    code: int = 0
    message: str = "ok"
    data: Any = None
    requestId: str = ""
