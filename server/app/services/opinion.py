"""评论导入与舆情判定：把「真实评论」变成可统计的舆情条目。

纪律：
1. 只分析真实存在的评论文本。导入多少条就是多少条，解析不出来的行如实计数，不补不编。
2. 情感判定是显式规则（词典 + 星级），纯函数、可单测；大模型复核在 API 层做，失败就保留规则结果。
3. 幂等：同一条评论（同一商品 + 同一文本）重复导入只落一条，统计不会被刷大。
"""
from __future__ import annotations

import hashlib
import re
import uuid

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import OpinionItem, Product, Review
from app.services import sentiment

MIN_CONTENT_LEN = 4      # 少于 4 个有效字无法判断情感，直接丢弃并计数
MAX_CONTENT_LEN = 500

# 行首的序号/项目符号：复制粘贴过来的评论常带「1.」「①」「- 」
# 阿拉伯数字必须带标点，否则「5分 包装破损」里的 5 会被当成序号吃掉
_LEADING_MARK = re.compile(
    r"^\s*(?:\d+[.、)）]|[①②③④⑤⑥⑦⑧⑨⑩]+[.、)）]?|[•·\-*]+|\(\d+\))\s*"
)
# 「5分」「4星」这类行首评分
_RATING_PREFIX = re.compile(r"^([1-5])\s*[分星]\s*[:：]?\s*(.+)$")


def normalize(text: str) -> str:
    """去首尾空白、去掉行首序号、压缩连续空白。"""
    s = (text or "").replace("\u3000", " ").strip()
    s = _LEADING_MARK.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def _effective_len(text: str) -> int:
    return len(re.sub(r"[^\w\u4e00-\u9fff]", "", text or ""))


def parse_text(text: str) -> tuple[list[dict], int]:
    """把粘贴文本解析成评论条目。

    支持三种写法（每行一条）：
      - 纯内容：保温杯保温效果很好
      - 昵称｜评分｜内容：张三｜5｜保温杯保温效果很好
      - 行首评分：5分 保温杯保温效果很好

    返回 (条目列表, 无法解析的行数)。无法解析的行不猜、不补。
    """
    items: list[dict] = []
    skipped = 0
    for raw in (text or "").splitlines():
        line = normalize(raw)
        if not line:
            continue

        nickname, rating, content = "", 0, line
        parts = [p.strip() for p in re.split(r"[|｜]", line)]
        if len(parts) >= 3:
            nickname = parts[0][:64]
            m = re.search(r"[1-5]", parts[1])
            rating = int(m.group(0)) if m else 0
            content = " ".join(p for p in parts[2:] if p)
        else:
            m = _RATING_PREFIX.match(line)
            if m:
                rating = int(m.group(1))
                content = m.group(2).strip()

        content = content[:MAX_CONTENT_LEN]
        if _effective_len(content) < MIN_CONTENT_LEN:
            skipped += 1
            continue
        items.append({"nickname": nickname, "rating": rating, "content": content})
    return items, skipped


def judge(content: str, rating: int = 0) -> str:
    """情感判定：词典为主，星级兜底与否决。

    - 打了 1~2 星一律判负向：买家已经明确不满意，词典说「还行」也不推翻。
    - 4~5 星但文本没情绪词，判正向：星级本身就是态度。
    - 其余按词典（含否定翻转）。
    """
    base = sentiment.classify(content)
    if rating and rating <= 2:
        return "负向"
    if rating and rating >= 4 and base == "中性":
        return "正向"
    return base


def ref_of(product_id: str, content: str) -> str:
    """幂等键：同一商品 + 同一文本 → 同一条。"""
    raw = f"{product_id or ''}|{normalize(content)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:32]


def _title_of(db: Session, product_id: str) -> str:
    if not product_id:
        return ""
    p = db.get(Product, product_id)
    return p.title if p else ""


def _save(db: Session, rows: list[dict], batch: str, source: str) -> dict:
    """落库并跳过已存在的幂等键。返回 {imported, duplicated}。"""
    refs = [r["ref"] for r in rows]
    existing: set[str] = set()
    for i in range(0, len(refs), 200):
        chunk = refs[i : i + 200]
        existing |= {
            r[0]
            for r in db.query(OpinionItem.external_ref).filter(OpinionItem.external_ref.in_(chunk)).all()
        }

    imported = 0
    duplicated = 0
    seen: set[str] = set()
    for r in rows:
        if r["ref"] in existing or r["ref"] in seen:
            duplicated += 1
            continue
        seen.add(r["ref"])
        db.add(
            OpinionItem(
                id=f"op-{uuid.uuid4().hex[:12]}",
                external_ref=r["ref"],
                source=source,
                product_id=r.get("productId", ""),
                product_title=r.get("productTitle", ""),
                nickname=r.get("nickname", ""),
                rating=int(r.get("rating") or 0),
                content=r["content"],
                sentiment=r["sentiment"],
                reviewed_by="rule",
                batch=batch,
            )
        )
        imported += 1
    return {"imported": imported, "duplicated": duplicated}


PLATFORM_SOURCE_LABELS: dict[str, str] = {
    "douyin": "抖音评论",
    "xiaohongshu": "小红书评论",
    "video_account": "微信视频号评论",
    "kuaishou": "快手评论",
    "wechat_private": "微信私域评论",
    "pdd": "拼多多评论",
    "taobao": "淘宝/天猫评论",
}


def resolve_platform_source(platform: str, default: str = "外部导入") -> str:
    key = (platform or "").strip().lower()
    if not key or key == "all":
        return default
    return PLATFORM_SOURCE_LABELS.get(key, f"{platform.strip()}评论")


def import_text(
    db: Session,
    text: str,
    product_id: str = "",
    batch: str = "",
    platform: str = "",
) -> dict:
    """粘贴导入：外部平台/别的手机上复制来的真实评论。"""
    items, skipped = parse_text(text)
    title = _title_of(db, product_id)
    source_label = resolve_platform_source(platform, default="外部导入")
    rows = [
        {
            "ref": ref_of(product_id, it["content"]),
            "productId": product_id,
            "productTitle": title,
            "nickname": it["nickname"],
            "rating": it["rating"],
            "content": it["content"],
            "sentiment": judge(it["content"], it["rating"]),
        }
        for it in items
    ]
    res = _save(db, rows, batch, source_label)
    return {**res, "parsed": len(items), "skipped": skipped, "source": source_label}


def import_reviews(db: Session, product_id: str = "", batch: str = "") -> dict:
    """从小程序真实评价（reviews 表）导入：每条都绑定真实订单，可追溯。"""
    q = db.query(Review)
    if product_id:
        q = q.filter(Review.product_id == product_id)
    rows = []
    for r in q.order_by(Review.created_at.desc()).all():
        content = normalize(r.content)[:MAX_CONTENT_LEN]
        if _effective_len(content) < MIN_CONTENT_LEN:
            continue
        rows.append(
            {
                "ref": f"rv:{r.id}",
                "productId": r.product_id,
                "productTitle": _title_of(db, r.product_id),
                "nickname": r.nickname or "匿名买家",
                "rating": int(r.rating or 0),
                "content": content,
                "sentiment": judge(content, int(r.rating or 0)),
            }
        )
    res = _save(db, rows, batch, "小程序评价")
    return {**res, "parsed": len(rows), "skipped": 0, "source": "小程序评价"}


def import_platform_leads(
    db: Session,
    platform: str = "all",
    product_id: str = "",
    batch: str = "",
) -> dict:
    """从多平台自动获客评论池（AcquisitionLead）一键导入抖音/小红书/视频号/快手/微信私域评论。"""
    from app.models import AcquisitionLead

    q = db.query(AcquisitionLead)
    plat_key = (platform or "all").strip().lower()
    if plat_key and plat_key != "all":
        q = q.filter(AcquisitionLead.platform == plat_key)
    if product_id:
        q = q.filter(AcquisitionLead.product_id == product_id)

    leads = q.order_by(AcquisitionLead.created_at.desc()).all()
    by_source: dict[str, list[dict]] = {}
    parsed = 0
    for ld in leads:
        content = normalize(ld.comment_text)[:MAX_CONTENT_LEN]
        if _effective_len(content) < MIN_CONTENT_LEN:
            continue
        parsed += 1
        src = resolve_platform_source(ld.platform, default="多平台评论")
        pid = ld.product_id or ""
        ptitle = ld.product_title or _title_of(db, pid)
        by_source.setdefault(src, []).append(
            {
                "ref": f"acq:{ld.id}",
                "productId": pid,
                "productTitle": ptitle,
                "nickname": (ld.customer_name or "公域访客")[:64],
                "rating": 0,
                "content": content,
                "sentiment": judge(content, 0),
            }
        )

    total_imported = 0
    total_duplicated = 0
    for src, src_rows in by_source.items():
        res = _save(db, src_rows, batch, src)
        total_imported += res["imported"]
        total_duplicated += res["duplicated"]

    source_label = "多平台评论" if plat_key in ("", "all") else resolve_platform_source(plat_key, "多平台评论")
    return {
        "imported": total_imported,
        "duplicated": total_duplicated,
        "parsed": parsed,
        "skipped": 0,
        "source": source_label,
    }


def match_product(db: Session, name: str) -> tuple[str, str]:
    """按名称找库内商品：先精确，再包含（双向），都没有就返回 ("", "")。

    返回 (product_id, product_title)。匹配不到不是错误：评论照样导入，只是归到「未关联商品」。
    多个候选时优先在售商品，再取标题最长的那个：避免「保温杯」这种简称命中已下架的长标题。
    """
    key = (name or "").strip()
    if not key:
        return "", ""
    rows = db.query(Product.id, Product.title, Product.status).all()
    exact = [(pid, title) for pid, title, _ in rows if (title or "").strip() == key]
    if exact:
        return exact[0][0], exact[0][1]
    contains = [
        (pid, title, status)
        for pid, title, status in rows
        if key in (title or "") or (title or "") in key
    ]
    if contains:
        on_sale = [r for r in contains if (r[2] or "") == "在售"]
        pool = on_sale or contains
        best = max(pool, key=lambda r: len(r[1] or ""))
        return best[0], best[1]
    return "", ""


def import_items(
    db: Session,
    items: list[dict],
    batch: str = "",
    source: str = "Excel导入",
    default_product_id: str = "",
) -> dict:
    """结构化条目导入（Excel 上传用）。

    items 每项：{nickname, rating, content, productName}。
    商品按名称匹配库内商品；表里没写商品名时用 default_product_id 兜底；
    两者都没有就保留为空，统计里归为「未关联商品」。
    """
    fallback_id, fallback_title = ("", "")
    if default_product_id:
        p = db.get(Product, default_product_id)
        if p is not None:
            fallback_id, fallback_title = p.id, p.title

    rows = []
    for it in items:
        content = normalize(it.get("content", ""))[:MAX_CONTENT_LEN]
        if _effective_len(content) < MIN_CONTENT_LEN:
            continue
        name = (it.get("productName") or "").strip()
        pid, title = match_product(db, name)
        if not pid and not name and fallback_id:
            pid, title = fallback_id, fallback_title
        # 幂等键要能区分「同文本不同商品」：匹配到用 id，否则用原始名称
        ref_key = pid or (f"name:{name}" if name else "")
        rows.append(
            {
                "ref": ref_of(ref_key, content),
                "productId": pid,
                "productTitle": title or name,
                "nickname": (it.get("nickname") or "")[:64],
                "rating": int(it.get("rating") or 0),
                "content": content,
                "sentiment": judge(content, int(it.get("rating") or 0)),
            }
        )
    res = _save(db, rows, batch, source)
    return {**res, "parsed": len(rows), "skipped": 0, "source": source}


def stats(db: Session, product_id: str = "") -> dict:
    """舆情统计：分布、负向率、负向样本、按商品/来源分布。"""
    q = db.query(OpinionItem)
    if product_id:
        q = q.filter(OpinionItem.product_id == product_id)

    counts = {"正向": 0, "中性": 0, "负向": 0}
    for s, c in q.with_entities(OpinionItem.sentiment, func.count(OpinionItem.id)).group_by(OpinionItem.sentiment).all():
        counts[s or "中性"] = int(c)
    total = sum(counts.values())

    negatives = [
        {
            "id": r.id,
            "content": r.content,
            "nickname": r.nickname,
            "rating": r.rating,
            "productTitle": r.product_title,
            "source": r.source,
            "topic": r.topic,
            "reviewedBy": r.reviewed_by,
            "createdAt": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
        }
        for r in q.filter(OpinionItem.sentiment == "负向")
        .order_by(OpinionItem.created_at.desc(), OpinionItem.id.desc())
        .limit(20)
        .all()
    ]

    by_product = [
        {"productId": pid or "", "title": title or "未关联商品", "count": int(c)}
        for pid, title, c in q.with_entities(
            OpinionItem.product_id, OpinionItem.product_title, func.count(OpinionItem.id)
        )
        .group_by(OpinionItem.product_id, OpinionItem.product_title)
        .order_by(func.count(OpinionItem.id).desc())
        .limit(10)
        .all()
    ]
    by_source = [
        {"source": s or "外部导入", "count": int(c)}
        for s, c in q.with_entities(OpinionItem.source, func.count(OpinionItem.id)).group_by(OpinionItem.source).all()
    ]

    return {
        "counts": counts,
        "total": total,
        "negativeRate": round(counts["负向"] / total, 3) if total else 0,
        "negativeSamples": negatives,
        "byProduct": by_product,
        "bySource": by_source,
    }


def clear(db: Session, batch: str = "") -> int:
    q = db.query(OpinionItem)
    if batch:
        q = q.filter(OpinionItem.batch == batch)
    n = q.delete(synchronize_session=False)
    return int(n)
