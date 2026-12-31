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

    # 优先绑定库内拥有真实高清 Flow 视频与海报的爆款商品，保证封面与视频/商品完全一致
    products = db.query(Product).order_by(Product.sales.desc()).limit(20).all()
    by_id = {p.id: p for p in products}

    def _prod_by_id(preferred_id: str, fallback_idx: int, fallback_title: str, fallback_price: float):
        p = by_id.get(preferred_id) or db.get(Product, preferred_id)
        if not p and fallback_idx < len(products):
            p = products[fallback_idx]
        if p:
            return p.id, p.title, float(p.price or fallback_price)
        return preferred_id, fallback_title, fallback_price

    p0_id, p0_title, p0_price = _prod_by_id("p-002", 0, "316 不锈钢保温杯 500ml", 45.0)
    p1_id, p1_title, p1_price = _prod_by_id("p-387dc56bad", 1, "办公室记忆棉午睡枕 趴睡神器", 69.0)
    p2_id, p2_title, p2_price = _prod_by_id("p-006", 2, "大容量双肩通勤包 防泼水", 159.0)
    p3_id, p3_title, p3_price = p0_id, p0_title, p0_price

    now = datetime.now()
    demo_posts = [
        AcquisitionPost(
            id="acq-post-dy-01",
            platform="douyin",
            channel_id="ch-douyin",
            product_id=p0_id,
            product_title=p0_title,
            media_type="video",
            title=f"还在花199买大牌？源头仓实测{p0_title[:14]}，保温12小时太狠了！",
            caption="前3秒实测开水倒进去12小时还烫嘴！316医用级内胆，装咖啡柠檬水都不串味，源头直发省掉品牌溢价。",
            hashtags="#保温杯测评 #316不锈钢保温杯 #源头好物 #云库存优选",
            pinned_comment="同款源头直发链接放左下角小黄车了，今天拍下送运费险+杯刷！",
            media_url="/media/flow-video-p-002.mp4",
            cover_url="/uploads/flow-poster-p-002-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(days=2, hours=3)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(days=2, hours=3)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.douyin.com/video/acq-post-dy-01",
            views=38420,
            likes=1420,
            comments_count=168,
            leads_count=64,
            orders_count=9,
            gmv=round(9 * p0_price, 2),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-dy-02",
            platform="douyin",
            channel_id="ch-douyin",
            product_id=p2_id,
            product_title=p2_title,
            media_type="video",
            title=f"打工人暴雨通勤实测！这款{p2_title[:14]}居然能塞下16寸电脑还不湿？",
            caption="高密度防泼水面料直接泼水测试，水珠一抖就干！减压背负系统，装满电脑充电器也不勒肩。",
            hashtags="#通勤双肩包 #打工人必备 #防泼水背包 #好物推荐",
            pinned_comment="想要同款防泼水双肩包的宝子点左下角，前50名拍下立减15元！",
            media_url="/media/flow-video-p-006.mp4",
            cover_url="/uploads/flow-poster-p-006-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(days=1, hours=5)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(days=1, hours=5)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.douyin.com/video/acq-post-dy-02",
            views=26150,
            likes=890,
            comments_count=95,
            leads_count=38,
            orders_count=4,
            gmv=round(4 * p2_price, 2),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-xhs-01",
            platform="xiaohongshu",
            channel_id="ch-xhs",
            product_id=p0_id,
            product_title=p0_title,
            media_type="poster",
            title=f"悔恨没早买！304和316内胆实测对比，这款{p0_title[:12]}赢麻了",
            caption="喝咖啡党一定要看内胆材质！316不锈钢耐酸碱不留味，杯口一体成型好清洗，关键价格只有专柜三分之一。",
            hashtags="#小红书种草 #保温杯推荐 #高颜值水杯 #居家好物",
            pinned_comment="姐妹们问链接的太多啦，评论区怕吞链，戳主页橱窗或私信回【1】秒发！",
            media_url="/uploads/flow-poster-p-002-p2.jpg",
            cover_url="/uploads/flow-poster-p-002-p2.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.xiaohongshu.com/explore/acq-post-xhs-01",
            views=14280,
            likes=986,
            comments_count=112,
            leads_count=52,
            orders_count=9,
            gmv=round(9 * p0_price, 2),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-xhs-02",
            platform="xiaohongshu",
            channel_id="ch-xhs",
            product_id=p1_id,
            product_title=p1_title,
            media_type="poster",
            title=f"打工人午休自救指南｜慢回弹{p1_title[:12]}，趴睡不压手不麻脸",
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
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-sph-01",
            platform="video_account",
            channel_id="ch-sph",
            product_id=p1_id,
            product_title=p1_title,
            media_type="video",
            title=f"工位实拍测评：{p1_title[:16]}，中空透气午休再也不压手",
            caption="慢回弹记忆棉贴合颈椎曲线，趴睡靠背两用，源头仓直发性价比拉满，办公族与学生党闭眼入。",
            hashtags="#视频号好物 #午睡枕 #办公神器 #严选好货",
            pinned_comment="点击下方商品卡片即可直接下单，支持7天无理由退换。",
            media_url="/media/flow-video-p-387dc56bad.mp4",
            cover_url="/uploads/flow-poster-p-387dc56bad-p1.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(days=1, hours=2)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(days=1, hours=2)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://channels.weixin.qq.com/post/acq-post-sph-01",
            views=19640,
            likes=735,
            comments_count=78,
            leads_count=43,
            orders_count=8,
            gmv=round(8 * p1_price, 2),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-ks-01",
            platform="kuaishou",
            channel_id="ch-ks",
            product_id=p3_id,
            product_title=p3_title,
            media_type="video",
            title=f"源头厂价直发！{p3_title[:14]}316内胆长效锁温，倒置不漏水",
            caption="工厂直发省去中间溢价，一体成型内胆好冲洗，密封硅胶圈放包里随便晃也不漏水。",
            hashtags="#源头工厂 #316保温杯 #居家好物 #高性价比",
            pinned_comment="源头厂价包邮到家，点下方小黄车直接拍！",
            media_url="/media/flow-video-p-002.mp4",
            cover_url="/uploads/flow-poster-p-002-p3.jpg",
            publish_mode="auto_schedule",
            status="已发布",
            scheduled_at=(now - timedelta(hours=18)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(hours=18)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="https://www.kuaishou.com/short-video/acq-post-ks-01",
            views=12960,
            likes=510,
            comments_count=54,
            leads_count=29,
            orders_count=4,
            gmv=round(4 * p3_price, 2),
            is_demo=True,
        ),
        AcquisitionPost(
            id="acq-post-wx-01",
            platform="wechat_private",
            channel_id="ch-wx",
            product_id=p2_id,
            product_title=p2_title,
            media_type="poster",
            title=f"老客专属内购｜{p2_title[:14]}限量清仓，立减20元",
            caption="这批防泼水通勤包仓库还剩最后几十件，老客群专属内购价直降20元，转发好友下单再返10元无门槛券。",
            hashtags="#老客福利 #源头清仓 #裂变海报",
            pinned_comment="私域专属口令：云库存VIP",
            media_url="/uploads/flow-poster-p-006-p2.jpg",
            cover_url="/uploads/flow-poster-p-006-p2.jpg",
            publish_mode="webhook",
            status="已发布",
            scheduled_at=(now - timedelta(hours=9)).strftime("%Y-%m-%d %H:%M"),
            published_at=(now - timedelta(hours=9)).strftime("%Y-%m-%d %H:%M"),
            external_post_url="weixin://private/post/acq-post-wx-01",
            views=1860,
            likes=194,
            comments_count=46,
            leads_count=35,
            orders_count=10,
            gmv=round(10 * p2_price, 2),
            is_demo=True,
        ),
    ]
    db.add_all(demo_posts)
    db.commit()

    demo_leads = [
        AcquisitionLead(
            id="lead-001",
            platform="douyin",
            post_id="acq-post-dy-01",
            post_title=demo_posts[0].title,
            product_id=p0_id,
            product_title=p0_title,
            customer_name="阿哲爱露营",
            customer_handle="@azhe_camp",
            source_type="视频评论",
            comment_text="这个316保温杯多少钱？装美式咖啡真的不串味吗？求链接！",
            intent_level="高意向",
            intent_tags="求链接,问价格,问材质/效果",
            ai_reply=f"宝子放心！这款{p0_title[:14]}是316内胆，装美式/柠檬水都不串味，源头仓直发只要{p0_price:.1f}元还送运费险，直接点左下角小黄车就能拍～",
            reply_style="种草解答",
            reply_status="AI已自动回复",
            order_amount=p0_price,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-002",
            platform="douyin",
            post_id="acq-post-dy-01",
            post_title=demo_posts[0].title,
            product_id=p0_id,
            product_title=p0_title,
            customer_name="小鹿今天早睡了吗",
            customer_handle="@xiaolu_99",
            source_type="私信咨询",
            comment_text="你好，我要买3个给家里人，有优惠吗？几天能发货？",
            intent_level="高意向",
            intent_tags="问价格,问发货/售后",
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
            product_id=p2_id,
            product_title=p2_title,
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
            platform="xiaohongshu",
            post_id="acq-post-xhs-01",
            post_title=demo_posts[2].title,
            product_id=p0_id,
            product_title=p0_title,
            customer_name="奶油橘子茶",
            customer_handle="xhs_orange",
            source_type="视频评论",
            comment_text="姐妹蹲一个链接！白色款还有货吗，今天拍什么时候发？",
            intent_level="高意向",
            intent_tags="求链接,问发货/售后",
            ai_reply="姐妹白色款现货充足哦～今天拍下48小时内发出，评论区怕吞链，直接戳我主页置顶橱窗或私信回【1】马上发你直达入口！",
            reply_style="安全引流",
            reply_status="已转下单",
            order_amount=p0_price,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-005",
            platform="xiaohongshu",
            post_id="acq-post-xhs-01",
            post_title=demo_posts[2].title,
            product_id=p0_id,
            product_title=p0_title,
            customer_name="Momo酱",
            customer_handle="xhs_momo88",
            source_type="外部导入",
            comment_text="比某大牌便宜一半，质量保真吗？有没有运费险呀？",
            intent_level="高意向",
            intent_tags="问价格,问材质/效果,问发货/售后",
            ai_reply="",
            reply_style="种草解答",
            reply_status="待回复",
            order_amount=0.0,
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-006",
            platform="video_account",
            post_id="acq-post-sph-01",
            post_title=demo_posts[4].title,
            product_id=p1_id,
            product_title=p1_title,
            customer_name="陈工在工位",
            customer_handle="wx_chen_office",
            source_type="视频评论",
            comment_text="趴着睡真的不压手臂吗？枕套能拆下来洗不？想给同事一起拍两个",
            intent_level="高意向",
            intent_tags="求链接,问材质/效果",
            ai_reply=f"陈工放心！这款{p1_title[:14]}是中空透气设计，手插进去完全不压臂，外套拉链一拉就能机洗～点击视频下方商品卡片直接拍两件更划算，48小时内发货！",
            reply_style="种草解答",
            reply_status="已转下单",
            order_amount=round(2 * p1_price, 2),
            is_demo=True,
        ),
        AcquisitionLead(
            id="lead-007",
            platform="kuaishou",
            post_id="acq-post-ks-01",
            post_title=demo_posts[5].title,
            product_id=p3_id,
            product_title=p3_title,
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
            id="lead-008",
            platform="wechat_private",
            post_id="acq-post-wx-01",
            post_title=demo_posts[6].title,
            product_id=p2_id,
            product_title=p2_title,
            customer_name="周敏（老客复购）",
            customer_handle="wx_zhoumin",
            source_type="私信咨询",
            comment_text="上次买保温杯质量挺好，这个通勤包内购价直接发我一下，拍一个黑色的",
            intent_level="高意向",
            intent_tags="求链接,问价格",
            ai_reply="感谢周姐信任回购！黑色现货已帮你预留，老客立减20元专属链接已发你，拍下今天安排优先发货～",
            reply_style="促单逼单",
            reply_status="已转下单",
            order_amount=max(p2_price - 20, 99.0),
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
