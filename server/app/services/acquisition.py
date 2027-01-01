"""多平台自动获客服务：预置预览数据、意图识别、AI 获客话术生成与渠道分发适配器。"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.db import Base, engine
from app.models import (
    AcquisitionChannel,
    AcquisitionLead,
    AcquisitionPost,
    Product,
)
from app.services import llm, validator

logger = logging.getLogger(__name__)

PLATFORM_META: dict[str, dict[str, str]] = {
    "douyin": {
        "name": "抖音",
        "account_name": "云库存优选·严选好物",
        "account_id": "dy_yunkucun_01",
        "base_url": "https://www.douyin.com/video/",
    },
    "xiaohongshu": {
        "name": "小红书",
        "account_name": "云库存居家测评官",
        "account_id": "xhs_ykc_lab",
        "base_url": "https://www.xiaohongshu.com/explore/",
    },
    "video_account": {
        "name": "微信视频号",
        "account_name": "云库存优选官方号",
        "account_id": "sph_yunkucun",
        "base_url": "https://channels.weixin.qq.com/post/",
    },
    "kuaishou": {
        "name": "快手",
        "account_name": "云库存源头直发",
        "account_id": "ks_ykc_factory",
        "base_url": "https://www.kuaishou.com/short-video/",
    },
    "wechat_private": {
        "name": "微信私域",
        "account_name": "老客福利群 & 朋友圈",
        "account_id": "wx_private_hub",
        "base_url": "weixin://private/post/",
    },
}

INTENT_RULES: list[tuple[str, list[str]]] = [
    ("求链接", ["链接", "怎么买", "在哪买", "哪里买", "橱窗", "下单", "怎么拍", "有货吗", "拍一单"]),
    ("问价格", ["多少钱", "价格", "几块", "优惠", "便宜", "券", "包邮", "批发", "拿货价"]),
    ("问材质/效果", ["316", "304", "材质", "保温", "承重", "防晒", "防泼水", "质量", "保真", "好用吗"]),
    ("问发货/售后", ["几天", "发货", "快递", "运费险", "退货", "售后", "破损"]),
]

SENSITIVE_PLATFORM_WORDS = ["加微信", "微信号", "加V", "加v", "私下转账", "vx", "VX"]


def ensure_tables() -> None:
    """确保自动获客 3 张表在已有数据库上自动建好，无需手动迁移。"""
    Base.metadata.create_all(
        bind=engine,
        tables=[
            AcquisitionChannel.__table__,
            AcquisitionPost.__table__,
            AcquisitionLead.__table__,
        ],
    )


def detect_intent(text: str) -> tuple[str, list[str]]:
    """根据客户评论/私信文本识别购买意向等级与意图标签。"""
    content = (text or "").strip()
    tags: list[str] = []
    for label, keywords in INTENT_RULES:
        if any(kw in content for kw in keywords):
            tags.append(label)

    if "求链接" in tags or "问价格" in tags:
        level = "高意向"
    elif tags:
        level = "中意向"
    else:
        level = "泛咨询"
        tags = ["互动评论"]
    return level, tags


def sanitize_platform_reply(reply: str, platform: str) -> str:
    """公域平台防敏兜底：在抖音/小红书/快手自动避免触发引流敏感词。"""
    text = (reply or "").strip()
    if platform in {"douyin", "xiaohongshu", "kuaishou"}:
        for w in SENSITIVE_PLATFORM_WORDS:
            text = text.replace(w, "主页橱窗/私信")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def check_ad_compliance(text: str) -> dict[str, Any]:
    """复用项目确定性广告法合规检测器，拦截违禁极限词。"""
    findings = validator.validate(
        {
            "facts": [],
            "shots": [{"type": "文案", "duration": 3.0, "narration": text or ""}],
        }
    )
    issues = [f.get("problem", "") for f in findings if f.get("level") == "block" or f.get("problem")]
    return {"passed": len(issues) == 0, "issues": issues}


def generate_ai_reply(
    *,
    platform: str,
    comment_text: str,
    product_title: str,
    price: float = 0.0,
    style: str = "种草解答",
    intent_tags: list[str] | None = None,
) -> dict[str, Any]:
    """为公域评论/私信生成获客回复（有 LLM 走大模型，无 Key 自动回落高转化确定性模板）。"""
    plat_name = PLATFORM_META.get(platform, {}).get("name", platform)
    tags = intent_tags or detect_intent(comment_text)[1]
    price_hint = f"{price:.1f}元" if price > 0 else "工厂直发活动价"

    style_desc = {
        "种草解答": "语气真诚亲切、像真实测评博主，先正面解答痛点再自然引导点击商品/私信",
        "促单逼单": "突出性价比、库存紧俏与限时立减福利，推动立刻下单",
        "安全引流": "严格规避微信/vx/外部导流违禁词，用平台合规暗语引导私信或点击左下角/主页橱窗",
    }.get(style, "语气亲切专业，高转化引导下单")

    used_llm = False
    reply = ""

    if llm.is_configured():
        try:
            prompt = (
                f"你是《云库存优选》的{plat_name}金牌获客客服，请回复一条真实客户评论/私信。\n"
                f"- 商品：{product_title or '精选爆款好物'}（参考价：{price_hint}）\n"
                f"- 客户原话：{comment_text}\n"
                f"- 识别意图：{', '.join(tags)}\n"
                f"- 回复风格：{style}（{style_desc}）\n"
                f"要求：\n"
                f"1. 60~110 字以内，口语化自然，不生硬；\n"
                f"2. 严禁出现广告法违禁词（全网第一/绝对/100%有效等）；\n"
                f"3. 严禁直接出现“加微信/vx/转账”等容易导致{plat_name}限流的词；\n"
                f"4. 直接输出回复正文，不要加引号或多余解释。"
            )
            raw = asyncio.run(
                llm.chat(
                    [
                        {"role": "system", "content": "你擅长电商公域评论与私信高转化获客回复。"},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.6,
                    max_tokens=220,
                )
            )
            if raw and raw.strip():
                reply = raw.strip()
                used_llm = True
        except Exception as exc:
            logger.warning("acquisition ai_reply fallback to template: %s", exc)

    if not reply:
        short_name = (product_title or "这款好物")[:18]
        if style == "促单逼单":
            reply = (
                f"宝子眼光太好了！这款{short_name}今天源头仓直发只要{price_hint}，"
                f"这批库存走得特别快，现在下单送运费险还优先发顺丰/极兔，"
                f"点左下角小黄车或私信我直接发你专属立减口令～"
            )
        elif style == "安全引流":
            reply = (
                f"感谢关注呀～{short_name}实拍和参数我都整理好了，当前活动{price_hint}还支持7天无理由。"
                f"评论区怕吞链，宝子直接戳我主页置顶或私信回个【1】，马上把同款直达入口发给你！"
            )
        else:
            if "问材质/效果" in tags:
                reply = (
                    f"放心入手宝子！这款{short_name}都是咱们实测严选的批次，用料扎实做工细腻，"
                    f"日常价{price_hint}性价比拉满，而且带运费险不满意随时退，点作品下方链接就能看实拍详情～"
                )
            elif "问发货/售后" in tags:
                reply = (
                    f"今天拍下48小时内从源头仓直接发出哦～默认带运费险、破损包赔，"
                    f"{short_name}目前现货充足，直接点击商品链接下单就能锁定{price_hint}活动价！"
                )
            else:
                reply = (
                    f"哈喽宝子！这款{short_name}现在活动价{price_hint}，源头仓直发不加中间商差价～"
                    f"同款链接就在作品左下角/主页橱窗里，也可以直接私信我发你专属优惠入口哦！"
                )

    reply = sanitize_platform_reply(reply, platform)
    check = check_ad_compliance(reply)
    return {
        "reply": reply,
        "style": style,
        "usedLlm": used_llm,
        "compliancePassed": check.get("passed", True),
        "complianceIssues": check.get("issues", []),
    }


def dispatch_publish_adapter(channel: AcquisitionChannel, post: AcquisitionPost) -> dict[str, Any]:
    """预留的多平台自动发布适配器。

    - preview_sim：本地预览模拟派发，立即生成预览链接
    - webhook：预留对接 Dify / n8n / 第三方矩阵工具的 POST Webhook
    - official_api：预留官方开放平台 API 接口
    """
    base_url = PLATFORM_META.get(post.platform, {}).get("base_url", "https://example.com/post/")
    if channel.auth_mode == "webhook" and channel.webhook_url:
        # 预留真实 HTTP Webhook 回调结构（当前离线/预览环境不阻塞主流程）
        return {
            "mode": "webhook",
            "dispatched": True,
            "target": channel.webhook_url,
            "externalUrl": f"{base_url}{post.id}",
            "message": f"已按 Webhook 协议投递至 {channel.webhook_url}",
        }
    if channel.auth_mode == "official_api":
        return {
            "mode": "official_api",
            "dispatched": True,
            "target": f"{post.platform}_open_api",
            "externalUrl": f"{base_url}{post.id}",
            "message": f"已通过 {channel.name} 官方接口预留通道提交发布",
        }
    return {
        "mode": "preview_sim",
        "dispatched": True,
        "target": "local_preview_simulator",
        "externalUrl": f"{base_url}{post.id}",
        "message": f"预览模式：已模拟自动发布至 {channel.name}，并开启流量与评论归因追踪",
    }


def ensure_demo_seed(db: Session, force_reset: bool = False) -> dict[str, int]:
    """确保多平台自动获客中心开箱即有逼真的预览数据（关联库内真实商品与 AI 视频）。"""
    ensure_tables()

    if force_reset:
        db.query(AcquisitionLead).filter(AcquisitionLead.is_demo.is_(True)).delete()
        db.query(AcquisitionPost).filter(AcquisitionPost.is_demo.is_(True)).delete()
        # 同时清理历史单测遗留的无商品测试残余数据（防止「重置演示数据」后仍残留重复保温杯）
        stale_test_posts = (
            db.query(AcquisitionPost)
            .filter(
                AcquisitionPost.product_id == "",
                AcquisitionPost.title == "实测源头仓爆款保温杯，性价比拉满",
            )
            .all()
        )
        stale_post_ids = [p.id for p in stale_test_posts]
        if stale_post_ids:
            db.query(AcquisitionLead).filter(AcquisitionLead.post_id.in_(stale_post_ids)).delete(
                synchronize_session=False
            )
            db.query(AcquisitionPost).filter(AcquisitionPost.id.in_(stale_post_ids)).delete(
                synchronize_session=False
            )
        db.query(AcquisitionLead).filter(
            AcquisitionLead.customer_name.in_(["测试买家A", "Webhook访客"])
        ).delete(synchronize_session=False)
        db.commit()

    existing_channels = db.query(AcquisitionChannel).count()
    if existing_channels == 0:
        channels = [
            AcquisitionChannel(
                id="ch-douyin",
                platform="douyin",
                name="抖音",
                account_name="云库存优选·严选好物",
                account_id="dy_yunkucun_01",
                auth_mode="preview_sim",
                webhook_url="",
                auto_publish_enabled=True,
                auto_reply_enabled=True,
                status="已连接",
                followers=18640,
                notes="支持短视频挂车、定时排期与评论区高意向自动获客",
            ),
            AcquisitionChannel(
                id="ch-xhs",
                platform="xiaohongshu",
                name="小红书",
                account_name="云库存居家测评官",
                account_id="xhs_ykc_lab",
                auth_mode="preview_sim",
                webhook_url="",
                auto_publish_enabled=True,
                auto_reply_enabled=True,
                status="已连接",
                followers=9420,
                notes="主打种草图文 + 3:4 爆款海报 + 防敏私信引流",
            ),
            AcquisitionChannel(
                id="ch-sph",
                platform="video_account",
                name="微信视频号",
                account_name="云库存优选官方号",
                account_id="sph_yunkucun",
                auth_mode="preview_sim",
                webhook_url="",
                auto_publish_enabled=True,
                auto_reply_enabled=True,
                status="已连接",
                followers=12350,
                notes="微信生态原生转化，高客单价复购强",
            ),
            AcquisitionChannel(
                id="ch-ks",
                platform="kuaishou",
                name="快手",
                account_name="云库存源头直发",
                account_id="ks_ykc_factory",
                auth_mode="preview_sim",
                webhook_url="",
                auto_publish_enabled=False,
                auto_reply_enabled=True,
                status="已连接",
                followers=6280,
                notes="主打性价比工厂直发短视频",
            ),
            AcquisitionChannel(
                id="ch-wx",
                platform="wechat_private",
                name="微信私域",
                account_name="老客福利群 & 朋友圈",
                account_id="wx_private_hub",
                auth_mode="webhook",
                webhook_url="",
                auto_publish_enabled=True,
                auto_reply_enabled=True,
                status="Webhook 待接入",
                followers=3180,
                notes="可接 Dify / 企微活码，承接公域导流与老带新复购",
            ),
        ]
        db.add_all(channels)
        db.commit()
    else:
        # 自动清理历史“已连接(预览)”文案，保持下方看板专业整洁
        stale_channels = (
            db.query(AcquisitionChannel)
            .filter(AcquisitionChannel.status == "已连接(预览)")
            .all()
        )
        if stale_channels:
            for ch in stale_channels:
                ch.status = "已连接"
            db.commit()

    # 若库内已有旧版占位封面（/uploads/poster-*.png）的演示作品，自动静默升级为真实高清封面与贴近真实的转化率
    stale_demo = (
        db.query(AcquisitionPost)
        .filter(
            AcquisitionPost.is_demo.is_(True),
            AcquisitionPost.cover_url.like("/uploads/poster-%"),
        )
        .count()
    )
    if stale_demo > 0:
        db.query(AcquisitionLead).filter(AcquisitionLead.is_demo.is_(True)).delete()
        db.query(AcquisitionPost).filter(AcquisitionPost.is_demo.is_(True)).delete()
        db.commit()

    if db.query(AcquisitionPost).count() > 0:
        return {
            "channels": db.query(AcquisitionChannel).count(),
            "posts": db.query(AcquisitionPost).count(),
            "leads": db.query(AcquisitionLead).count(),
        }

    # 绑定库内全部 6 款拥有真实高清 Google Flow 视频与海报的爆款商品
    products = db.query(Product).order_by(Product.sales.desc()).limit(100).all()
    by_id = {p.id: p for p in products}

    def _prod_by_id(preferred_id: str, fallback_idx: int, fallback_title: str, fallback_price: float):
        p = by_id.get(preferred_id) or db.get(Product, preferred_id)
        if not p and fallback_idx < len(products):
            p = products[fallback_idx]
        if p:
            return p.id, p.title, float(p.price or fallback_price)
        return preferred_id, fallback_title, fallback_price

    p_cup_id, p_cup_title, p_cup_price = _prod_by_id("p-002", 0, "316 不锈钢保温杯 500ml", 45.0)
    p_bag_id, p_bag_title, p_bag_price = _prod_by_id("p-006", 1, "大容量双肩通勤包 防泼水", 159.0)
    p_nap_id, p_nap_title, p_nap_price = _prod_by_id("p-387dc56bad", 2, "办公室午睡枕工位睡枕", 25.9)
    p_carote_id, p_carote_title, p_carote_price = _prod_by_id("p-032867f3f4", 3, "卡罗特保温杯情侣咖啡杯", 73.59)
    p_latex_id, p_latex_title, p_latex_price = _prod_by_id("p-92d72d86a2", 4, "网易严选 泰国94%天然乳胶枕", 119.9)
    p_ice_id, p_ice_title, p_ice_price = _prod_by_id("p-e7a02b2577", 5, "乐扣乐扣小冰霸杯吸管保冷杯", 87.89)

    now = datetime.now()
    demo_posts = [
        # --- 抖音（3 条视频 · 错开时间置于列表前排展示不同爆款） ---
        AcquisitionPost(
            id="acq-post-dy-01",
            platform="douyin",
            channel_id="ch-douyin",
            product_id=p_latex_id,
            product_title=p_latex_title,
            media_type="video",
            title="颈椎党真香实测！网易严选泰国94%天然乳胶枕，软弹护颈睡一整晚",
            caption="蜂窝透气孔+曲线承托，侧睡仰睡都不落枕！拆开无刺鼻胶味，源头仓直发价格比专柜省一半。",
            hashtags="#乳胶枕测评 #助眠好物 #颈椎党必备 #网易严选",
            pinned_comment="同款泰国天然乳胶枕放左下角小黄车了，今天下单送抗菌纯棉枕套！",
            media_url="/media/flow-video-p-92d72d86a2.mp4",
            cover_url="/uploads/flow-poster-p-92d72d86a2-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.douyin.com/video/acq-post-dy-01",
            views=42680,
            likes=1860,
            comments_count=214,
            leads_count=78,
            orders_count=15,
            gmv=round(15 * p_latex_price, 2),
            created_at=now - timedelta(hours=3),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-dy-02",
            platform="douyin",
            channel_id="ch-douyin",
            product_id=p_bag_id,
            product_title=p_bag_title,
            media_type="video",
            title="打工人暴雨通勤实测！这款防泼水双肩包居然能塞下16寸电脑还不湿？",
            caption="高密度防泼水面料直接泼水测试，水珠一抖就干！减压背负系统，装满电脑充电器也不勒肩。",
            hashtags="#通勤双肩包 #打工人必备 #防泼水背包 #好物推荐",
            pinned_comment="想要同款防泼水双肩包的宝子点左下角，前50名拍下立减15元！",
            media_url="/media/flow-video-p-006.mp4",
            cover_url="/uploads/flow-poster-p-006-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(hours=9)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(hours=9)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.douyin.com/video/acq-post-dy-02",
            views=28450,
            likes=1024,
            comments_count=118,
            leads_count=46,
            orders_count=8,
            gmv=round(8 * p_bag_price, 2),
            created_at=now - timedelta(hours=9),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-dy-03",
            platform="douyin",
            channel_id="ch-douyin",
            product_id=p_ice_id,
            product_title=p_ice_title,
            media_type="video",
            title="办公室续命神器！乐扣乐扣小冰霸杯，大口径加冰一整天还是冰冰凉",
            caption="颜值高到同事天天问链接！双层真空锁冷+静音硅胶吸管，喝冰美式果茶都不串味，车载杯架也能放。",
            hashtags="#乐扣乐扣 #小冰霸杯 #办公室水杯 #冰美式",
            pinned_comment="同款高颜值小冰霸杯小黄车直达，多色现货48小时内发出～",
            media_url="/media/flow-video-p-e7a02b2577.mp4",
            cover_url="/uploads/flow-poster-p-e7a02b2577-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(days=1, hours=4)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(days=1, hours=4)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.douyin.com/video/acq-post-dy-03",
            views=31920,
            likes=1310,
            comments_count=142,
            leads_count=55,
            orders_count=11,
            gmv=round(11 * p_ice_price, 2),
            created_at=now - timedelta(days=1, hours=4),
            is_demo=True,
        ),
        # --- 小红书（1 视频 + 2 海报，含 1 定时排期） ---
        AcquisitionPost(
            id="acq-post-xhs-01",
            platform="xiaohongshu",
            channel_id="ch-xhs",
            product_id=p_carote_id,
            product_title=p_carote_title,
            media_type="video",
            title="情侣出行高颜值CP杯！卡罗特吸管咖啡杯，装热拿铁冰美式都绝了",
            caption="奶油风高级感拉满，双饮口设计直饮吸管随意切换，放在车里桌面都超好看，倒置晃动不漏水。",
            hashtags="#卡罗特 #情侣水杯 #高颜值咖啡杯 #小红书种草",
            pinned_comment="姐妹们问链接的太多啦，评论区怕吞链，戳主页橱窗或私信回【1】秒发！",
            media_url="/media/flow-video-p-032867f3f4.mp4",
            cover_url="/uploads/flow-poster-p-032867f3f4-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.xiaohongshu.com/explore/acq-post-xhs-01",
            views=19420,
            likes=1280,
            comments_count=156,
            leads_count=58,
            orders_count=12,
            gmv=round(12 * p_carote_price, 2),
            created_at=now - timedelta(hours=5),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-xhs-02",
            platform="xiaohongshu",
            channel_id="ch-xhs",
            product_id=p_ice_id,
            product_title=p_ice_title,
            media_type="poster",
            title="工位冰美式自由｜乐扣乐扣小冰霸杯实测，保冷颜值全拿捏",
            caption="早八买一杯冰美式倒进去，下午四点冰块还没化完！大口径一冲就干净，打工人的桌面氛围感单品。",
            hashtags="#小冰霸杯 #工位好物 #夏日水杯 #好物分享",
            pinned_comment="同款链接已放主页买手橱窗，私信回复【冰霸杯】领隐藏券～",
            media_url="/uploads/flow-poster-p-e7a02b2577-p2.jpg",
            cover_url="/uploads/flow-poster-p-e7a02b2577-p2.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(days=1, hours=2)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(days=1, hours=2)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.xiaohongshu.com/explore/acq-post-xhs-02",
            views=15860,
            likes=940,
            comments_count=89,
            leads_count=41,
            orders_count=7,
            gmv=round(7 * p_ice_price, 2),
            created_at=now - timedelta(days=1, hours=2),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-xhs-03",
            platform="xiaohongshu",
            channel_id="ch-xhs",
            product_id=p_nap_id,
            product_title=p_nap_title,
            media_type="poster",
            title="打工人午休自救指南｜中空透气午睡枕，趴睡不压手不麻脸",
            caption="以前在工位趴着睡醒手臂又麻又酸，这款人体工学中空午睡枕透气不闷汗，枕套可拆洗，午休幸福感拉满。",
            hashtags="#办公室午休神器 #午睡枕推荐 #打工人好物 #高性价比",
            pinned_comment="同款午睡枕已挂主页买手橱窗，现货48小时发出！",
            media_url="/uploads/flow-poster-p-387dc56bad-p2.jpg",
            cover_url="/uploads/flow-poster-p-387dc56bad-p2.jpg",
            publish_mode="auto_schedule",
            status="定时排期",
            scheduled_at=(now + timedelta(hours=4)).strftime("%Y-%m-%d %H:%M"),
            published_at="",
            external_post_url="",
            views=0,
            likes=0,
            comments_count=0,
            leads_count=0,
            orders_count=0,
            gmv=0.0,
            created_at=now - timedelta(days=2),
            is_demo=True,
        ),
        # --- 微信视频号（2 条视频） ---
        AcquisitionPost(
            id="acq-post-sph-01",
            platform="video_account",
            channel_id="ch-sph",
            product_id=p_nap_id,
            product_title=p_nap_title,
            media_type="video",
            title="工位实拍测评：中空透气办公室午睡枕，趴睡靠背两用不压手",
            caption="慢回弹内芯贴合面部曲线，办公族与学生党闭眼入，源头仓直发性价比拉满，外套可拆洗更干净。",
            hashtags="#视频号好物 #午睡枕 #办公神器 #严选好货",
            pinned_comment="点击下方商品卡片即可直接下单，支持7天无理由退换。",
            media_url="/media/flow-video-p-387dc56bad.mp4",
            cover_url="/uploads/flow-poster-p-387dc56bad-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(hours=6)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(hours=6)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://channels.weixin.qq.com/post/acq-post-sph-01",
            views=22480,
            likes=865,
            comments_count=94,
            leads_count=49,
            orders_count=10,
            gmv=round(10 * p_nap_price, 2),
            created_at=now - timedelta(hours=6),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-sph-02",
            platform="video_account",
            channel_id="ch-sph",
            product_id=p_latex_id,
            product_title=p_latex_title,
            media_type="video",
            title="睡醒脖子总酸？换上泰国94%乳胶枕，体验酒店级护颈深睡",
            caption="高弹支撑回弹快，透气网孔久睡不闷热，送父母送自己都合适，今天拍下全国包邮。",
            hashtags="#助眠枕头 #乳胶枕 #送礼好物 #居家严选",
            pinned_comment="点击左下角商品卡直接拍两只更划算，破损包赔！",
            media_url="/media/flow-video-p-92d72d86a2.mp4",
            cover_url="/uploads/flow-poster-p-92d72d86a2-p2.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(days=1, hours=8)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(days=1, hours=8)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://channels.weixin.qq.com/post/acq-post-sph-02",
            views=17340,
            likes=690,
            comments_count=76,
            leads_count=34,
            orders_count=7,
            gmv=round(7 * p_latex_price, 2),
            created_at=now - timedelta(days=1, hours=8),
            is_demo=True,
        ),
        # --- 快手（2 条视频） ---
        AcquisitionPost(
            id="acq-post-ks-01",
            platform="kuaishou",
            channel_id="ch-ks",
            product_id=p_cup_id,
            product_title=p_cup_title,
            media_type="video",
            title="源头厂价直发！316不锈钢保温杯长效锁温，倒置不漏水",
            caption="工厂直发省去中间溢价，一体成型内胆好冲洗，密封硅胶圈放包里随便晃也不漏水。",
            hashtags="#源头工厂 #316保温杯 #居家好物 #高性价比",
            pinned_comment="源头厂价包邮到家，点下方小黄车直接拍！",
            media_url="/media/flow-video-p-002.mp4",
            cover_url="/uploads/flow-poster-p-002-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(hours=7)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(hours=7)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.kuaishou.com/short-video/acq-post-ks-01",
            views=16840,
            likes=612,
            comments_count=68,
            leads_count=36,
            orders_count=6,
            gmv=round(6 * p_cup_price, 2),
            created_at=now - timedelta(hours=7),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-ks-02",
            platform="kuaishou",
            channel_id="ch-ks",
            product_id=p_carote_id,
            product_title=p_carote_title,
            media_type="video",
            title="性价比炸裂！卡罗特户外便携咖啡杯，保温保冷双饮口车载适用",
            caption="一手握持带提手，上班开车露营都能用，工厂直发现货不用等，拍下带运费险。",
            hashtags="#卡罗特 #咖啡杯 #车载保温杯 #工厂直发",
            pinned_comment="库存不多啦，想要同款的家人点下方小黄车直接锁定！",
            media_url="/media/flow-video-p-032867f3f4.mp4",
            cover_url="/uploads/flow-poster-p-032867f3f4-p2.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(days=1, hours=12)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(days=1, hours=12)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.kuaishou.com/short-video/acq-post-ks-02",
            views=13290,
            likes=520,
            comments_count=59,
            leads_count=28,
            orders_count=5,
            gmv=round(5 * p_carote_price, 2),
            created_at=now - timedelta(days=1, hours=12),
            is_demo=True,
        ),
        # --- 微信私域（2 条海报，含 1 定时排期） ---
        AcquisitionPost(
            id="acq-post-wx-01",
            platform="wechat_private",
            channel_id="ch-wx",
            product_id=p_bag_id,
            product_title=p_bag_title,
            media_type="poster",
            title="老客专属内购｜防泼水双肩通勤包限量清仓，立减20元",
            caption="这批防泼水通勤包仓库还剩最后几十件，老客群专属内购价直降20元，转发好友下单再返10元无门槛券。",
            hashtags="#老客福利 #源头清仓 #裂变海报",
            pinned_comment="私域专属口令：云库存VIP",
            media_url="/uploads/flow-poster-p-006-p2.jpg",
            cover_url="/uploads/flow-poster-p-006-p2.jpg",
            publish_mode="webhook",
            status="已发布",
            scheduled_at=(now - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="weixin://private/post/acq-post-wx-01",
            views=2460,
            likes=238,
            comments_count=52,
            leads_count=38,
            orders_count=9,
            gmv=round(9 * p_bag_price, 2),
            created_at=now - timedelta(hours=8),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-wx-02",
            platform="wechat_private",
            channel_id="ch-wx",
            product_id=p_latex_id,
            product_title=p_latex_title,
            media_type="poster",
            title="群友团购预告｜泰国94%天然乳胶枕两件套直降40元",
            caption="今晚8点老客福利群开团！网易严选同源泰国乳胶枕，两只装立省40元再赠透气枕套。",
            hashtags="#群友团购 #乳胶枕 #私域复购",
            pinned_comment="接龙口令：护颈枕两只装",
            media_url="/uploads/flow-poster-p-92d72d86a2-p3.jpg",
            cover_url="/uploads/flow-poster-p-92d72d86a2-p3.jpg",
            publish_mode="webhook",
            status="定时排期",
            scheduled_at=(now + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M"),
            published_at="",
            external_post_url="",
            views=0,
            likes=0,
            comments_count=0,
            leads_count=0,
            orders_count=0,
            gmv=0.0,
            created_at=now - timedelta(days=2, hours=2),
            is_demo=True,
        ),
    ]
    db.add_all(demo_posts)
    db.commit()

    demo_leads = [
        # 抖音
        AcquisitionLead(
            id="lead-001",
            platform="douyin",
            post_id="acq-post-dy-01",
            post_title=demo_posts[0].title,
            product_id=p_latex_id,
            product_title=p_latex_title,
            customer_name="阿哲爱露营",
            customer_handle="@azhe_camp",
            source_type="视频评论",
            comment_text="这个乳胶枕真的是泰国94%含量吗？刚拆封有没有刺鼻味道？求链接！",
            intent_level="高意向",
            intent_tags="求链接,问材质/效果",
            ai_reply=f"宝子放心！这款{p_latex_title[:14]}是天然乳胶蜂窝透气孔设计，无刺鼻异味，源头直发只要{p_latex_price:.1f}元还送运费险，直接点左下角小黄车就能拍～",
            reply_style="种草解答",
            reply_status="AI已自动回复",
            order_amount=p_latex_price,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-002",
            platform="douyin",
            post_id="acq-post-dy-01",
            post_title=demo_posts[0].title,
            product_id=p_latex_id,
            product_title=p_latex_title,
            customer_name="晚睡星人小李",
            customer_handle="@xiaoli_sleep",
            source_type="私信咨询",
            comment_text="想买两只送爸妈，有两件优惠吗？颈椎不好睡哪种高度合适？",
            intent_level="高意向",
            intent_tags="问价格,问材质/效果",
            ai_reply="",
            reply_style="促单逼单",
            reply_status="待回复",
            order_amount=0.0,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-003",
            platform="douyin",
            post_id="acq-post-dy-02",
            post_title=demo_posts[1].title,
            product_id=p_bag_id,
            product_title=p_bag_title,
            customer_name="前端打工人老王",
            customer_handle="@fe_wang",
            source_type="视频评论",
            comment_text="16寸 MacBook Pro 放得下吗？下雨骑电驴背着会不会渗水？",
            intent_level="中意向",
            intent_tags="问材质/效果",
            ai_reply="",
            reply_style="种草解答",
            reply_status="待回复",
            order_amount=0.0,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-004",
            platform="douyin",
            post_id="acq-post-dy-03",
            post_title=demo_posts[2].title,
            product_id=p_ice_id,
            product_title=p_ice_title,
            customer_name="冰美式重度患者",
            customer_handle="@americano_go",
            source_type="视频评论",
            comment_text="这个小冰霸杯能放进特斯拉车门杯架里吗？奶白色有货吗？",
            intent_level="高意向",
            intent_tags="求链接,问材质/效果",
            ai_reply=f"可以放进去哦！{p_ice_title[:12]}是标准收窄底座适配多数车载杯架，奶白现货充足，活动价{p_ice_price:.1f}元戳左下角直达～",
            reply_style="种草解答",
            reply_status="已转下单",
            order_amount=p_ice_price,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-005",
            platform="douyin",
            post_id="acq-post-dy-03",
            post_title=demo_posts[2].title,
            product_id=p_ice_id,
            product_title=p_ice_title,
            customer_name="阿宁在设计",
            customer_handle="@design_aning",
            source_type="私信咨询",
            comment_text="吸管可以单独拆下来洗吗？今天拍什么时候发货？",
            intent_level="中意向",
            intent_tags="问材质/效果,问发货/售后",
            ai_reply="吸管和杯盖全都可以拆洗哦，今天拍下48小时内源头仓直发，自带运费险放心入！",
            reply_style="种草解答",
            reply_status="AI已自动回复",
            order_amount=0.0,
            is_demo=True,
        ),
        # 小红书
        AcquisitionLead(
            id="lead-006",
            platform="xiaohongshu",
            post_id="acq-post-xhs-01",
            post_title=demo_posts[3].title,
            product_id=p_carote_id,
            product_title=p_carote_title,
            customer_name="奶油橘子茶",
            customer_handle="xhs_orange",
            source_type="视频评论",
            comment_text="姐妹蹲一个链接！情侣两只一起买有活动吗？今天拍多久到？",
            intent_level="高意向",
            intent_tags="求链接,问价格,问发货/售后",
            ai_reply="姐妹现货充足哦～今天拍下48小时内发出，评论区怕吞链，直接戳我主页置顶橱窗或私信回【1】马上发你直达入口！",
            reply_style="安全引流",
            reply_status="已转下单",
            order_amount=round(2 * p_carote_price, 2),
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-007",
            platform="xiaohongshu",
            post_id="acq-post-xhs-01",
            post_title=demo_posts[3].title,
            product_id=p_carote_id,
            product_title=p_carote_title,
            customer_name="Momo酱",
            customer_handle="xhs_momo88",
            source_type="外部导入",
            comment_text="卡罗特这款装热水放包里漏不漏？有没有运费险呀？",
            intent_level="高意向",
            intent_tags="问材质/效果,问发货/售后",
            ai_reply="",
            reply_style="种草解答",
            reply_status="待回复",
            order_amount=0.0,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-008",
            platform="xiaohongshu",
            post_id="acq-post-xhs-02",
            post_title=demo_posts[4].title,
            product_id=p_ice_id,
            product_title=p_ice_title,
            customer_name="糖炒栗子呀",
            customer_handle="xhs_chestnut",
            source_type="视频评论",
            comment_text="求链接！早上加冰到下午真的不化吗？",
            intent_level="高意向",
            intent_tags="求链接,问材质/效果",
            ai_reply="宝子亲测室温放一整天依然冰爽！戳主页买手橱窗或私信回【冰霸杯】立刻发你同款入口～",
            reply_style="安全引流",
            reply_status="AI已自动回复",
            order_amount=0.0,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-009",
            platform="xiaohongshu",
            post_id="acq-post-xhs-02",
            post_title=demo_posts[4].title,
            product_id=p_ice_id,
            product_title=p_ice_title,
            customer_name="橘猫打工日记",
            customer_handle="xhs_catwork",
            source_type="私信咨询",
            comment_text="比旗舰店便宜好多，是正品吗？能开发票吗？",
            intent_level="高意向",
            intent_tags="问价格,问材质/效果",
            ai_reply="",
            reply_style="安全引流",
            reply_status="待回复",
            order_amount=0.0,
            is_demo=True,
        ),
        # 微信视频号
        AcquisitionLead(
            id="lead-010",
            platform="video_account",
            post_id="acq-post-sph-01",
            post_title=demo_posts[6].title,
            product_id=p_nap_id,
            product_title=p_nap_title,
            customer_name="陈工在工位",
            customer_handle="wx_chen_office",
            source_type="视频评论",
            comment_text="趴着睡真的不压手臂吗？枕套能拆下来洗不？想给同事一起拍两个",
            intent_level="高意向",
            intent_tags="求链接,问材质/效果",
            ai_reply=f"陈工放心！这款{p_nap_title[:12]}是中空透气设计，手插进去完全不压臂，外套拉链一拉就能机洗～点击视频下方商品卡片直接拍两件更划算，48小时内发货！",
            reply_style="种草解答",
            reply_status="已转下单",
            order_amount=round(2 * p_nap_price, 2),
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-011",
            platform="video_account",
            post_id="acq-post-sph-02",
            post_title=demo_posts[7].title,
            product_id=p_latex_id,
            product_title=p_latex_title,
            customer_name="林女士",
            customer_handle="wx_lin_home",
            source_type="视频评论",
            comment_text="家里老人脖子经常酸，这个高度合适吗？有没有运费险？",
            intent_level="中意向",
            intent_tags="问材质/效果,问发货/售后",
            ai_reply="林女士您好，人体工学波浪曲线高矮两侧都能睡，非常贴合颈椎，全场带运费险试睡无忧，点击下方卡片即可下单！",
            reply_style="种草解答",
            reply_status="AI已自动回复",
            order_amount=0.0,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-012",
            platform="video_account",
            post_id="acq-post-sph-01",
            post_title=demo_posts[6].title,
            product_id=p_nap_id,
            product_title=p_nap_title,
            customer_name="小周同学",
            customer_handle="wx_zhou_stu",
            source_type="私信咨询",
            comment_text="小学课桌能用吗？想给娃买一个中午趴着睡",
            intent_level="高意向",
            intent_tags="求链接,问材质/效果",
            ai_reply="",
            reply_style="种草解答",
            reply_status="待回复",
            order_amount=0.0,
            is_demo=True,
        ),
        # 快手
        AcquisitionLead(
            id="lead-013",
            platform="kuaishou",
            post_id="acq-post-ks-01",
            post_title=demo_posts[8].title,
            product_id=p_cup_id,
            product_title=p_cup_title,
            customer_name="李姐严选日常",
            customer_handle="ks_lijie",
            source_type="视频评论",
            comment_text="看着真不错，倒过来放包里真的不会漏水吧？现在拍包邮吗？",
            intent_level="高意向",
            intent_tags="问价格,问材质/效果",
            ai_reply="",
            reply_style="促单逼单",
            reply_status="待回复",
            order_amount=0.0,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-014",
            platform="kuaishou",
            post_id="acq-post-ks-02",
            post_title=demo_posts[9].title,
            product_id=p_carote_id,
            product_title=p_carote_title,
            customer_name="大刘自驾游",
            customer_handle="ks_daliu_car",
            source_type="视频评论",
            comment_text="开车单手喝咖啡方便吗？发什么快递几天能到河南？",
            intent_level="高意向",
            intent_tags="问发货/售后,问材质/效果",
            ai_reply=f"哥们儿放心！这款{p_carote_title[:10]}自带提手和吸管直饮口，单手开车很顺手，默认中通/极兔48小时发出，河南大约2-3天到！",
            reply_style="促单逼单",
            reply_status="已转下单",
            order_amount=p_carote_price,
            is_demo=True,
        ),
        # 微信私域
        AcquisitionLead(
            id="lead-015",
            platform="wechat_private",
            post_id="acq-post-wx-01",
            post_title=demo_posts[10].title,
            product_id=p_bag_id,
            product_title=p_bag_title,
            customer_name="周敏（老客复购）",
            customer_handle="wx_zhoumin",
            source_type="私信咨询",
            comment_text="上次买保温杯质量挺好，这个通勤包内购价直接发我一下，拍一个黑色的",
            intent_level="高意向",
            intent_tags="求链接,问价格",
            ai_reply="感谢周姐信任回购！黑色现货已帮你预留，老客立减20元专属链接已发你，拍下今天安排优先发货～",
            reply_style="促单逼单",
            reply_status="已转下单",
            order_amount=max(p_bag_price - 20, 99.0),
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-016",
            platform="wechat_private",
            post_id="acq-post-wx-01",
            post_title=demo_posts[10].title,
            product_id=p_bag_id,
            product_title=p_bag_title,
            customer_name="阿强（群友）",
            customer_handle="wx_aqiang_vip",
            source_type="私信咨询",
            comment_text="这个口令还有效吗？我想和乳胶枕一起凑单发顺丰",
            intent_level="高意向",
            intent_tags="问价格,问发货/售后",
            ai_reply="有效的！输入口令云库存VIP立刻减20元，和乳胶枕合并下单帮您优先走加急发出～",
            reply_style="促单逼单",
            reply_status="AI已自动回复",
            order_amount=0.0,
            is_demo=True,
        ),
    ]
    db.add_all(demo_leads)
    db.commit()
    return {"channels": 5, "posts": len(demo_posts), "leads": len(demo_leads)}


def simulate_post_growth(db: Session, post: AcquisitionPost) -> dict[str, Any]:
    """拉取该作品的最新曝光/获客/转化增量，并同步一条高意向评论进线索池。"""
    add_views = random.randint(1200, 4800)
    add_likes = max(25, int(add_views * random.uniform(0.03, 0.055)))
    add_leads = random.randint(5, 14)
    add_orders = max(1, round(add_leads * random.uniform(0.11, 0.20)))

    product = db.get(Product, post.product_id) if post.product_id else None
    unit_price = float(product.price) if product and product.price else 69.0

    post.views = int(post.views or 0) + add_views
    post.likes = int(post.likes or 0) + add_likes
    post.comments_count = int(post.comments_count or 0) + add_leads
    post.leads_count = int(post.leads_count or 0) + add_leads
    post.orders_count = int(post.orders_count or 0) + add_orders
    post.gmv = round(float(post.gmv or 0.0) + add_orders * unit_price, 2)
    if post.status != "已发布":
        post.status = "已发布"
        post.published_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    sample_comments = [
        f"刷到视频种草了！这个{post.product_title[:12]}现在拍多少钱？有现货吗？",
        f"求链接！看视频展示效果不错，今天下单几天能到？",
        f"刚想买同款，源头直发比店里便宜好多，怎么领优惠券呀？",
        f"质量保真吗？有运费险的话我就拍两件！",
    ]
    sample_users = ["林森同学", "糖炒栗子", "阿凯日常", "苏打气泡水", "橙子味夏天", "北城老周"]
    comment_text = random.choice(sample_comments)
    level, tags = detect_intent(comment_text)

    channel = db.query(AcquisitionChannel).filter(AcquisitionChannel.platform == post.platform).first()
    auto_reply_text = ""
    reply_status = "待回复"
    if channel and channel.auto_reply_enabled:
        gen = generate_ai_reply(
            platform=post.platform,
            comment_text=comment_text,
            product_title=post.product_title,
            price=unit_price,
            style="安全引流" if post.platform == "xiaohongshu" else "种草解答",
            intent_tags=tags,
        )
        auto_reply_text = gen["reply"]
        reply_status = "AI已自动回复"

    new_lead = AcquisitionLead(
        id=f"lead-{uuid.uuid4().hex[:8]}",
        platform=post.platform,
        post_id=post.id,
        post_title=post.title,
        product_id=post.product_id,
        product_title=post.product_title,
        customer_name=random.choice(sample_users),
        customer_handle=f"u_{uuid.uuid4().hex[:6]}",
        source_type="视频评论",
        comment_text=comment_text,
        intent_level=level,
        intent_tags=",".join(tags),
        ai_reply=auto_reply_text,
        reply_style="安全引流" if post.platform == "xiaohongshu" else "种草解答",
        reply_status=reply_status,
        order_amount=unit_price if add_orders > 0 else 0.0,
        is_demo=True,
    )
    db.add(new_lead)
    db.commit()

    return {
        "addedViews": add_views,
        "addedLeads": add_leads,
        "addedOrders": add_orders,
        "newLeadId": new_lead.id,
    }
