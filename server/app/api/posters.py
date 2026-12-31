"""免费海报生成 & 资产库 API：多引擎免费生图（默认智谱 CogView-3-Flash）+ 异步进度 + 派发分镜。"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.config import settings
from app.db import SessionLocal, get_db
from app.models import PosterAsset, Product, Storyboard, StoryboardShot
from app.schemas import PosterChatEditIn, PosterCleanRefIn, PosterGenerateIn, PosterPlanIn, PosterRegenerateIn
from app.services import image_gen, poster_composer, poster_planner, render

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/posters", tags=["海报"])

POSTER_TASKS: dict[str, dict[str, Any]] = {}


def poster_to_dict(row: PosterAsset) -> dict[str, Any]:
    return {
        "id": row.id,
        "batchId": row.batch_id,
        "productId": row.product_id,
        "storyboardId": row.storyboard_id,
        "seq": row.seq,
        "role": row.role,
        "camera": row.camera,
        "title": row.title,
        "prompt": row.prompt,
        "imageUrl": row.image_url,
        "ratio": row.ratio,
        "provider": row.provider,
        "model": row.model,
        "createdAt": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else "",
    }


def apply_posters_to_storyboard(
    db: Session,
    sb: Storyboard,
    posters: list[PosterAsset],
    manual_mapping: dict[str, str] | None = None,
    reset_ai_video: bool = True,
) -> dict[str, Any]:
    """把海报列表按智能匹配或手动映射写入分镜各镜头的 image 与 params。"""
    shots = sorted(sb.shots, key=lambda s: s.seq)
    if not shots or not posters:
        return {"matched": 0, "assignments": []}

    shot_dicts = [
        {
            "id": s.id,
            "seq": s.seq,
            "camera": s.camera,
            "visual": s.visual,
            "caption": s.caption,
            "narration": s.narration,
        }
        for s in shots
    ]
    # 智能派发给视频分镜时，自动过滤掉带卖点文字的电商海报（poster-ecom-*）
    usable_posters = (
        posters
        if manual_mapping
        else [p for p in posters if "poster-ecom-" not in (p.image_url or "")]
    )
    if not usable_posters:
        return {"matched": 0, "assignments": []}
    poster_dicts = [poster_to_dict(p) for p in usable_posters]
    matches = poster_planner.match_posters_to_shots(
        shot_dicts,
        poster_dicts,
        storyboard_id=sb.id,
        manual_mapping=manual_mapping or None,
    )

    shot_by_id = {s.id: s for s in shots}
    summary: list[dict[str, Any]] = []
    for m in matches:
        shot = shot_by_id.get(m["shotId"])
        p = m["poster"]
        if not shot:
            continue
        old_image = shot.image or ""
        new_image = str(p["imageUrl"] or "")
        changed = old_image != new_image
        shot.image = new_image

        try:
            params = json.loads(shot.params or "{}")
            if not isinstance(params, dict):
                params = {}
        except json.JSONDecodeError:
            params = {}

        params["posterId"] = p["id"]
        params["posterRole"] = p["role"]
        params["posterTitle"] = p["title"]
        params["posterCamera"] = p["camera"]
        params["posterProvider"] = p["provider"]
        params["posterModel"] = p["model"]
        params["posterReason"] = m["reason"]
        if reset_ai_video and changed:
            for key in ("aiVideo", "aiProvider", "aiModel", "useProductImage"):
                params.pop(key, None)
        shot.params = json.dumps(params, ensure_ascii=False)

        summary.append(
            {
                "shotId": shot.id,
                "seq": shot.seq,
                "posterId": p["id"],
                "posterRole": p["role"],
                "posterTitle": p["title"],
                "imageUrl": new_image,
                "reason": m["reason"],
            }
        )

    if not (sb.cover or "").strip() and summary:
        sb.cover = summary[0]["imageUrl"]

    db.commit()
    db.refresh(sb)
    return {"matched": len(summary), "assignments": summary}


def _run_poster_task(
    task_id: str,
    product_id: str,
    storyboard_id: str,
    reference_image: str,
    count: int,
    ratio: str,
    provider: str,
    model: str,
    style: str,
    auto_dispatch: bool,
    lock_real_shots: bool = True,
    ecommerce_layout: bool = False,
    highlights: list[str] | None = None,
    custom_specs: list[dict[str, Any]] | None = None,
) -> None:
    task = POSTER_TASKS[task_id]
    task.update(status="生成中", progress=5, note="正在读取商品与分镜信息…")
    db = SessionLocal()
    try:
        sb = db.get(Storyboard, storyboard_id) if storyboard_id else None
        effective_pid = product_id or (sb.product_id if sb else "")
        product = db.get(Product, effective_pid) if effective_pid else None

        title = (
            (sb.product_title if sb and sb.product_title else "")
            or (product.title if product else "")
            or "电商精选商品"
        )
        desc = product.description if product else ""
        clean_ref_cached = ""
        if product and product.extra:
            try:
                ex_obj = json.loads(product.extra)
                if isinstance(ex_obj, dict) and ex_obj.get("cleanRefImage"):
                    clean_ref_cached = str(ex_obj["cleanRefImage"]).strip()
            except json.JSONDecodeError:
                pass
        ref_image = (
            (reference_image or "").strip()
            or clean_ref_cached
            or (product.image if product and product.image else "")
            or (sb.cover if sb and sb.cover else "")
        )
        facts = json.loads(sb.facts or "[]") if sb and sb.facts else []
        if product and not facts:
            facts = [{"text": f"售价 {product.price:g} 元"}, {"text": f"平台 {product.platform}"}]

        target_provider = image_gen.resolve_provider(provider or None, model or None)
        target_model = (model or "").strip() or image_gen.default_model(target_provider)

        task.update(progress=10, note="正在识别商品实拍外观特征（视觉锚点提取）…")
        anchor_info = asyncio.run(
            poster_planner.extract_visual_anchor(
                product_title=title,
                product_description=desc,
                product_image=ref_image,
                facts=facts,
            )
        )
        visual_anchor = anchor_info["anchorText"]
        subject_lock = anchor_info.get("subjectLock") or title

        shot_dicts = []
        if sb and sb.shots:
            shot_dicts = [
                {
                    "id": s.id,
                    "seq": s.seq,
                    "camera": s.camera,
                    "visual": s.visual,
                    "caption": s.caption,
                    "narration": s.narration,
                    "params": render._shot_params_dict(s),
                }
                for s in sorted(sb.shots, key=lambda x: x.seq)
            ]

        # 提前读取商品实拍图字节（供 Qwen4-Max 多模态看图策划 + 阿里云千问 Qwen-Image-2.0 生图共用）
        ref_bytes: bytes | None = None
        ref_mime = "image/jpeg"
        if ref_image:
            ref_path = render.resolve_image(ref_image)
            ref_bytes, ref_mime = render.load_image_bytes(ref_path)

        use_native_typography = (
            ecommerce_layout
            and not bool(sb and shot_dicts)
            and target_provider in {"modelscope", "dashscope", "siliconflow", "google"}
        )

        clean_custom = [
            s for s in (custom_specs or []) if isinstance(s, dict) and str(s.get("prompt") or "").strip()
        ]
        if clean_custom:
            # 严格按用户审阅/修改后的提示词草案出图，不再额外重策划，绝不跑偏浪费钱
            specs = [
                {
                    "seq": int(s.get("seq") or i),
                    "role": str(s.get("role") or f"海报{i}")[:24],
                    "camera": render._normalize_camera(str(s.get("camera") or "中景")),
                    "title": str(s.get("title") or title[:12])[:36],
                    "subtitle": str(s.get("subtitle") or "")[:36],
                    "badges": [str(b).strip()[:10] for b in (s.get("badges") or []) if str(b).strip()][:3]
                    if isinstance(s.get("badges"), list)
                    else [],
                    "layoutStyle": str(s.get("layoutStyle") or "flagship_pills"),
                    "cleanPhotoPrompt": str(s.get("cleanPhotoPrompt") or "").strip(),
                    "prompt": str(s.get("prompt") or "").strip(),
                    "targetShotId": str(s.get("targetShotId") or ""),
                    "needsProduct": bool(s.get("needsProduct", True)),
                    "sceneMode": "storyboard" if bool(sb and shot_dicts) else "poster",
                    "nativeTypography": bool(s.get("nativeTypography", use_native_typography)),
                }
                for i, s in enumerate(clean_custom, 1)
            ]
            plan_meta = {
                "storyTheme": "",
                "styleBible": "",
                "subjectLock": subject_lock,
                "productInsights": [],
                "plannerModel": "user-confirmed",
                "posters": specs,
            }
            product_insights: list[str] = []
            task.update(progress=18, note=f"已按你确认的 {len(specs)} 条提示词开始精准出图…")
        else:
            task.update(
                progress=16,
                note=f"Qwen4-Max 首席产品设计师正在看图深度剖析优势并策划 {count} 张{'大牌设计海报' if use_native_typography else '商业视觉方案'}…",
            )
            plan_meta = asyncio.run(
                poster_planner.plan_posters_with_meta(
                    product_title=title,
                    visual_anchor=visual_anchor,
                    shots=shot_dicts or None,
                    count=count,
                    ratio=ratio,
                    style=style,
                    subject_lock=subject_lock,
                    native_typography=use_native_typography,
                    reference_image_bytes=ref_bytes,
                    reference_mime=ref_mime,
                )
            )
            specs = plan_meta["posters"]
            product_insights = plan_meta.get("productInsights") or []
            task.update(
                storyTheme=plan_meta.get("storyTheme", ""),
                styleBible=plan_meta.get("styleBible", ""),
                subjectLock=plan_meta.get("subjectLock", subject_lock),
                productInsights=product_insights,
                plannerModel=plan_meta.get("plannerModel", ""),
            )

        is_storyboard_mode = bool(sb and shot_dicts)
        # 旗舰海报版式卖点提炼：彻底摒弃「库存3件」「已热销1+件」与冗长 1688 标题堆砌，只保留精炼产品优势词
        ecom_highlights = [str(h).strip()[:9] for h in (highlights or []) if str(h).strip()]
        if not ecom_highlights:
            for f in facts:
                ft = str(f.get("text") if isinstance(f, dict) else f or "").strip()
                if ft and not any(bad in ft for bad in ("1688", "售价", "库存", "平台", "来源")) and len(ft) <= 12:
                    ecom_highlights.append(ft[:9])
            if not ecom_highlights:
                # 从商品视觉锚点与描述提取干净短卖点词
                cand_src = f"{plan_meta.get('subjectLock') or ''} {desc or ''} {title}"
                for kw, tag in (
                    ("记忆棉", "慢回弹支撑"),
                    ("冰丝", "冰丝透气"),
                    ("透气", "清爽不闷热"),
                    ("护颈", "科学护颈"),
                    ("环抱", "环抱贴合"),
                    ("U型", "人体工学"),
                    ("午睡", "工位午休"),
                    ("不锈钢", "316L内胆"),
                    ("保温", "长效锁温"),
                    ("轻便", "轻盈便携"),
                    ("防水", "防泼水耐磨"),
                    ("亲肤", "亲肤柔软"),
                ):
                    if kw in cand_src and tag not in ecom_highlights:
                        ecom_highlights.append(tag)
            for fallback_tag in ("精选材质", "匠心工艺", "质感升级"):
                if len(ecom_highlights) < 3 and fallback_tag not in ecom_highlights:
                    ecom_highlights.append(fallback_tag)
        # 精炼旗舰副标题（绝不印 30 字 1688 垃圾标题）
        flagship_subtitle = (plan_meta.get("storyTheme") or "").strip()[:22]
        if not flagship_subtitle or len(flagship_subtitle) > 22:
            flagship_subtitle = " · ".join(ecom_highlights[:2])

        batch_id = f"pb-{uuid.uuid4().hex[:10]}"
        created_rows: list[PosterAsset] = []
        errors: list[str] = []
        total = len(specs)
        real_count = 0

        for idx, spec in enumerate(specs, 1):
            needs_product = bool(spec.get("needsProduct", True))
            # 分镜剧照模式绝不走 lock_real_shots 硬贴带文字的 1688 白底原图！
            use_real = (
                (not is_storyboard_mode)
                and lock_real_shots
                and bool(ref_bytes)
                and (
                    spec.get("camera") == "特写"
                    or any(k in (spec.get("role") or "") for k in ("主体", "高光", "细节", "特写"))
                )
            )
            if use_real:
                mode = poster_composer.pick_mode(spec.get("role", ""), spec.get("camera", ""), spec.get("seq", idx))
                task.update(
                    progress=20 + int((idx - 1) / max(total, 1) * 72),
                    note=f"[实拍精修/pillow-{mode}] 正在锁死原图生成第 {idx}/{total} 张：{spec['role']} · {spec['title']}",
                )
            else:
                scene_tag = "真人分镜剧照" if is_storyboard_mode else "电商海报底图"
                task.update(
                    progress=20 + int((idx - 1) / max(total, 1) * 72),
                    note=f"[{target_provider}/{target_model}] 正在生成第 {idx}/{total} 张{scene_tag}：{spec['role']} · {spec['title']}",
                )
            try:
                if use_real and ref_bytes:
                    mode = poster_composer.pick_mode(
                        spec.get("role", ""), spec.get("camera", ""), spec.get("seq", idx)
                    )
                    res = poster_composer.save_composed_poster(ref_bytes, ratio=ratio, mode=mode)
                    real_count += 1
                else:
                    # 痛点引入镜（needsProduct=False）不传白底商品原图，防止 Qwen-Image-Edit 把商品强焊在画面中央
                    shot_ref_bytes = ref_bytes if needs_product else None
                    # 魔搭免费 Qwen/Qwen-Image-Edit 走「极简无字纯摄影大片 → 思源矢量高清排版」双阶段，100% 杜绝小字乱码与长文注意力稀释
                    use_clean_vector_stage = (
                        target_provider == "modelscope"
                        and ecommerce_layout
                        and not is_storyboard_mode
                    )
                    gen_prompt = (
                        (spec.get("cleanPhotoPrompt") or spec["prompt"])
                        if use_clean_vector_stage
                        else spec["prompt"]
                    )
                    res = asyncio.run(
                        image_gen.generate(
                            gen_prompt,
                            ratio=ratio,
                            provider=target_provider,
                            model=target_model,
                            reference_image_bytes=shot_ref_bytes,
                            reference_mime=ref_mime,
                        )
                    )

                # 思源矢量高清排版：
                # 1) 魔搭免费通道固定走「无字纯摄影大片 + 思源黑/宋体精准排版」，彻底零乱码、零断字；
                # 2) 其他未开启原生排版的文生图通道也走此排版层。
                need_vector_overlay = (
                    ecommerce_layout
                    and not is_storyboard_mode
                    and res.get("path")
                    and (target_provider == "modelscope" or not spec.get("nativeTypography"))
                )
                if need_vector_overlay:
                    spec_badges = spec.get("badges") if isinstance(spec.get("badges"), list) else None
                    laid = poster_composer.overlay_ecommerce_layout(
                        res["path"],
                        title=(spec.get("title") or title[:12]).strip(),
                        subtitle=(spec.get("subtitle") or flagship_subtitle).strip(),
                        highlights=(spec_badges or ecom_highlights)[:3],
                        layout_style=str(spec.get("layoutStyle") or "flagship_pills"),
                    )
                    res["url"] = laid["url"]
                    res["path"] = laid["path"]
                    res["bytes"] = laid["bytes"]
                row = PosterAsset(
                    id=f"ps-{uuid.uuid4().hex[:10]}",
                    batch_id=batch_id,
                    product_id=effective_pid,
                    storyboard_id=sb.id if sb else "",
                    seq=spec["seq"],
                    role=spec["role"],
                    camera=spec["camera"],
                    title=spec["title"],
                    prompt=spec["prompt"],
                    image_url=res["url"],
                    ratio=res["ratio"],
                    provider=res["provider"],
                    model=res["model"],
                )
                db.add(row)
                db.commit()
                db.refresh(row)
                created_rows.append(row)
                task["posters"] = [poster_to_dict(r) for r in created_rows]
                task["completed"] = len(created_rows)
            except Exception as exc:  # noqa: BLE001  单张失败保留已生成结果
                logger.warning("poster #%d generation failed: %s", idx, exc)
                errors.append(f"第{idx}张({spec['role']}): {str(exc)[:160]}")
                # 若第 1 张就遇到配额为 0（如未绑卡的 Google Free Tier），直接中止避免连续报错
                if idx == 1 and ("配额为 0" in str(exc) or "limit: 0" in str(exc)):
                    break

        if not created_rows:
            task.update(
                status="失败",
                progress=0,
                error="；".join(errors) or "海报生成全部失败",
                note="",
            )
            return

        dispatched: dict[str, Any] = {"matched": 0, "assignments": []}
        if auto_dispatch and sb and sb.shots:
            task.update(progress=95, note="海报已生成，正在智能派发到分镜各镜头…")
            dispatched = apply_posters_to_storyboard(db, sb, created_rows, reset_ai_video=True)

        summary_note = (
            f"已生成 {len(created_rows)}/{total} 张品牌级设计海报"
            + (f"（含 {real_count} 张实拍精修锁同款）" if real_count else f"（{target_provider}/{target_model}）")
            + (f" · 已自动派发到 {dispatched['matched']} 个镜头" if dispatched["matched"] else "")
            + (" · 已融合视觉识图锚点" if anchor_info["usedVision"] else "")
        )
        task.update(
            status="已完成",
            progress=100,
            batchId=batch_id,
            posters=[poster_to_dict(r) for r in created_rows],
            completed=len(created_rows),
            dispatched=dispatched,
            visualAnchor=visual_anchor,
            usedVision=anchor_info["usedVision"],
            productInsights=product_insights,
            error="；".join(errors) if errors else "",
            note=summary_note,
            finishedAt=datetime.now().isoformat(),
        )
    except Exception as exc:
        logger.exception("poster task failed: %s", exc)
        task.update(status="失败", progress=0, error=str(exc)[:300], note="")
    finally:
        db.close()


@router.get("/capability")
def poster_capability(request: Request):
    active_provider = settings.active_image_provider
    active_model = settings.active_image_model
    configured = image_gen.is_configured()
    return ok(
        {
            "configured": configured,
            "provider": active_provider,
            "model": active_model,
            "providers": image_gen.list_providers(),
            "ratios": [
                {"value": "9:16", "label": "9:16 竖屏海报（抖音/小红书短视频）"},
                {"value": "1:1", "label": "1:1 方形主图（商品卡/种草图）"},
                {"value": "16:9", "label": "16:9 横屏海报"},
            ],
            "defaultCount": 3,
            "visionEnabled": settings.vision_configured,
            "visionModel": settings.LLM_VISION_MODEL,
            "reason": "" if configured else image_gen.reason_unavailable(active_provider),
            "note": (
                "优先使用 Google Flow（Nano Banana 3 / 2.1）为商品生成 3 张差异化 3:4 商业宣传海报，"
                "支持一键同步到微信小程序首页种草区与商品详情页。"
            ),
        },
        request,
    )


def sort_posters_by_batch_and_seq(rows: list[PosterAsset]) -> list[PosterAsset]:
    """按「最新批次优先，同批次内严格 #1 → #5 正序」排序。

    单批 5 张图依次耗时 ~40 秒落库，直接按 created_at 倒序会把同一批倒排成 #5→#1。
    这里先计算每个 batch 的最新时间戳，确保新批次在前、批内按 seq 升序。
    """
    batch_latest: dict[str, float] = {}
    for r in rows:
        key = r.batch_id or r.id
        ts = r.created_at.timestamp() if r.created_at else 0.0
        if ts > batch_latest.get(key, -1.0):
            batch_latest[key] = ts
    return sorted(
        rows,
        key=lambda r: (
            -batch_latest.get(r.batch_id or r.id, 0.0),
            r.batch_id or r.id,
            int(r.seq or 0),
            r.created_at.timestamp() if r.created_at else 0.0,
        ),
    )


@router.get("")
def list_posters(
    request: Request,
    product_id: str = "",
    storyboard_id: str = "",
    batch_id: str = "",
    exclude_ecom: bool = False,
    poster_only: bool = False,
    limit: int = 40,
    db: Session = Depends(get_db),
):
    q = db.query(PosterAsset)
    if batch_id:
        q = q.filter(PosterAsset.batch_id == batch_id)
    elif exclude_ecom and storyboard_id:
        # 视频工厂剧照池严格隔离：只取属于当前分镜的无字剧照，绝不混入外部海报工厂的带字商业海报
        q = q.filter(PosterAsset.storyboard_id == storyboard_id)
    elif storyboard_id and product_id:
        q = q.filter(
            (PosterAsset.storyboard_id == storyboard_id) | (PosterAsset.product_id == product_id)
        )
    elif storyboard_id:
        q = q.filter(PosterAsset.storyboard_id == storyboard_id)
    elif product_id:
        q = q.filter(PosterAsset.product_id == product_id)

    if poster_only:
        # 海报工厂只展示独立生成的商业商品海报（排除视频工厂内部剧照）
        q = q.filter((PosterAsset.storyboard_id == "") | (PosterAsset.storyboard_id.is_(None)))

    if exclude_ecom:
        # 双重保险：过滤 Pillow 叠字海报与原生中文排版海报
        q = q.filter(~PosterAsset.image_url.contains("poster-ecom-"))
        q = q.filter(~PosterAsset.prompt.contains("精准中文排版"))
        q = q.filter(~PosterAsset.prompt.contains("minimalist Chinese typography"))

    rows = (
        q.order_by(PosterAsset.created_at.desc(), PosterAsset.seq.asc())
        .limit(max(1, min(limit, 100)))
        .all()
    )
    ordered = sort_posters_by_batch_and_seq(rows)
    return ok([poster_to_dict(r) for r in ordered], request)


@router.post("/clean-reference")
async def generate_clean_reference_endpoint(
    payload: PosterCleanRefIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """商品原图去字锁外观：一键洗掉 1688/拼多多促销文字并缓存无字高清参考图，供海报与视频共用。"""
    sb = db.get(Storyboard, payload.storyboardId) if payload.storyboardId else None
    effective_pid = payload.productId or (sb.product_id if sb else "")
    product = db.get(Product, effective_pid) if effective_pid else None
    if not product and not sb and not (payload.referenceImage or "").strip():
        raise ApiError("请提供 productId、storyboardId 或 referenceImage", 40040, 400)

    src_url = (
        (payload.referenceImage or "").strip()
        or (product.image if product and product.image else "")
        or (sb.cover if sb and sb.cover else "")
    )
    src_path = render.resolve_image(src_url) if src_url else None
    raw_bytes, mime = render.load_image_bytes(src_path) if src_path else (None, "image/jpeg")
    if not raw_bytes:
        raise ApiError("未找到可用的商品原图，请先上传商品图", 40042, 400)

    title = (
        (sb.product_title if sb and sb.product_title else "")
        or (product.title if product else "")
        or "电商商品"
    )
    ratio = payload.ratio if payload.ratio in image_gen.VALID_RATIOS else "9:16"
    try:
        res = await image_gen.generate_clean_reference(
            raw_bytes,
            product_title=title,
            ratio=ratio,
            provider=payload.provider.strip() or None,
            model=payload.model.strip() or None,
            reference_mime=mime,
        )
    except image_gen.ImageNotConfigured as exc:
        raise ApiError(str(exc), 50005, 503) from exc
    except image_gen.ImageGenError as exc:
        raise ApiError(str(exc), 50006, 502) from exc

    clean_url = res["url"]
    if product:
        try:
            ex = json.loads(product.extra) if product.extra else {}
            if not isinstance(ex, dict):
                ex = {}
        except json.JSONDecodeError:
            ex = {}
        ex["cleanRefImage"] = clean_url
        product.extra = json.dumps(ex, ensure_ascii=False)
    if sb:
        sb.cover = clean_url
    db.commit()

    return ok(
        {
            "url": clean_url,
            "filename": res.get("filename", ""),
            "provider": res.get("provider", ""),
            "model": res.get("model", ""),
            "ratio": res.get("ratio", ratio),
            "productId": effective_pid,
            "storyboardId": sb.id if sb else "",
        },
        request,
    )


@router.post("/plan")
async def plan_posters_preview(
    payload: PosterPlanIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """零生图费用预策划：调用免费 Qwen4-Max 亲眼看商品图，输出可审阅/编辑的设计提示词草案。"""
    product = db.get(Product, payload.productId) if payload.productId else None
    if payload.productId and not product:
        raise ApiError("商品不存在", 40430, 404)

    title = (product.title if product else "") or "电商精选商品"
    desc = (product.description if product else "") or ""
    ref_image = (payload.referenceImage or "").strip() or (product.image if product and product.image else "")
    facts = (
        [{"text": f"售价 {product.price:g} 元"}, {"text": f"平台 {product.platform}"}]
        if product
        else []
    )
    ref_bytes: bytes | None = None
    ref_mime = "image/jpeg"
    if ref_image:
        ref_bytes, ref_mime = render.load_image_bytes(render.resolve_image(ref_image))

    anchor_info = await poster_planner.extract_visual_anchor(
        product_title=title,
        product_description=desc,
        product_image=ref_image,
        facts=facts,
    )
    count = max(1, min(int(payload.count or 3), 6))
    ratio = payload.ratio if payload.ratio in image_gen.VALID_RATIOS else "3:4"
    plan_meta = await poster_planner.plan_posters_with_meta(
        product_title=title,
        visual_anchor=anchor_info["anchorText"],
        shots=None,
        count=count,
        ratio=ratio,
        style=payload.style,
        subject_lock=anchor_info.get("subjectLock") or title,
        native_typography=bool(payload.ecommerceLayout),
        reference_image_bytes=ref_bytes,
        reference_mime=ref_mime,
    )
    return ok(
        {
            "productId": payload.productId,
            "ratio": ratio,
            "plannerModel": plan_meta.get("plannerModel", ""),
            "storyTheme": plan_meta.get("storyTheme", ""),
            "styleBible": plan_meta.get("styleBible", ""),
            "subjectLock": plan_meta.get("subjectLock", ""),
            "productInsights": plan_meta.get("productInsights") or [],
            "drafts": plan_meta.get("posters") or [],
        },
        request,
    )


@router.post("/generate")
def generate_posters(
    payload: PosterGenerateIn,
    request: Request,
    tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    if not payload.productId and not payload.storyboardId:
        raise ApiError("请提供 productId 或 storyboardId", 40040, 400)
    if payload.productId and not db.get(Product, payload.productId):
        raise ApiError("商品不存在", 40430, 404)
    if payload.storyboardId and not db.get(Storyboard, payload.storyboardId):
        raise ApiError("分镜不存在", 40410, 404)

    target_provider = image_gen.resolve_provider(
        payload.provider.strip() or None, payload.model.strip() or None
    )
    if not image_gen.is_configured(target_provider):
        raise ApiError(image_gen.reason_unavailable(target_provider), 50005, 503)

    custom_count = len([s for s in (payload.customSpecs or []) if isinstance(s, dict) and str(s.get("prompt") or "").strip()])
    count = custom_count if custom_count > 0 else max(1, min(int(payload.count or 5), 8))
    ratio = payload.ratio if payload.ratio in image_gen.VALID_RATIOS else "9:16"
    task_id = f"pt-{uuid.uuid4().hex[:10]}"
    POSTER_TASKS[task_id] = {
        "id": task_id,
        "status": "排队中",
        "progress": 0,
        "total": count,
        "completed": 0,
        "provider": target_provider,
        "model": payload.model.strip() or image_gen.default_model(target_provider),
        "ratio": ratio,
        "batchId": "",
        "posters": [],
        "dispatched": {"matched": 0, "assignments": []},
        "note": "任务已提交，准备生成海报…",
        "error": "",
        "createdAt": datetime.now().isoformat(),
    }
    tasks.add_task(
        _run_poster_task,
        task_id,
        payload.productId,
        payload.storyboardId,
        payload.referenceImage,
        count,
        ratio,
        payload.provider,
        payload.model,
        payload.style,
        payload.autoDispatch,
        payload.lockRealShots,
        payload.ecommerceLayout,
        payload.highlights,
        payload.customSpecs,
    )
    return ok(
        {
            "taskId": task_id,
            "status": "排队中",
            "total": count,
            "provider": target_provider,
        },
        request,
    )


@router.get("/tasks/{task_id}")
def get_poster_task(task_id: str, request: Request):
    task = POSTER_TASKS.get(task_id)
    if not task:
        raise ApiError("海报任务不存在或已过期", 40441, 404)
    return ok(task, request)


@router.post("/{poster_id}/regenerate")
async def regenerate_poster(
    poster_id: str,
    payload: PosterRegenerateIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """重画单张海报，并自动同步已使用该海报的分镜镜头。"""
    row = db.get(PosterAsset, poster_id)
    if not row:
        raise ApiError("海报不存在", 40442, 404)

    use_ratio = (payload.ratio or "").strip() or row.ratio or "9:16"
    use_prompt = (payload.prompt or "").strip() or row.prompt

    if payload.useRealPhoto:
        ref_src = (payload.referenceImage or "").strip()
        if not ref_src and row.product_id:
            prod = db.get(Product, row.product_id)
            ref_src = prod.image if prod and prod.image else ""
        ref_path = render.resolve_image(ref_src) if ref_src else None
        raw_bytes, _ = render.load_image_bytes(ref_path) if ref_path else (None, "")
        if not raw_bytes:
            raise ApiError("未找到可用的商品实拍图，请先上传商品图或选择有图的商品", 40042, 400)
        mode = poster_composer.pick_mode(row.role or "", row.camera or "", int(row.seq or 1))
        try:
            res = poster_composer.save_composed_poster(raw_bytes, ratio=use_ratio, mode=mode)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(f"实拍精修失败: {exc}", 50007, 500) from exc
    else:
        target_provider = image_gen.resolve_provider(
            payload.provider.strip() or (row.provider if row.provider != "local_real" else "") or None,
            payload.model.strip() or None,
        )
        if not image_gen.is_configured(target_provider):
            raise ApiError(image_gen.reason_unavailable(target_provider), 50005, 503)

        if not (payload.prompt or "").strip() and render._normalize_camera(row.camera or "") == "特写":
            # 重画特写时自动补上防漂移加固，避免沿用旧 Prompt 再次画成别款
            use_prompt = poster_planner.reinforce_closeup_prompt(use_prompt)
        use_model = (payload.model or "").strip() or image_gen.default_model(target_provider)

        ref_bytes: bytes | None = None
        ref_mime = "image/jpeg"
        if target_provider in {"modelscope", "dashscope", "google", "siliconflow"}:
            ref_src = (payload.referenceImage or "").strip()
            if not ref_src and row.product_id:
                prod = db.get(Product, row.product_id)
                if prod and prod.extra:
                    try:
                        ex = json.loads(prod.extra)
                        if isinstance(ex, dict) and ex.get("cleanRefImage"):
                            ref_src = str(ex["cleanRefImage"]).strip()
                    except json.JSONDecodeError:
                        pass
                if not ref_src and prod and prod.image:
                    ref_src = prod.image
            if ref_src:
                ref_bytes, ref_mime = render.load_image_bytes(render.resolve_image(ref_src))

        try:
            res = await image_gen.generate(
                use_prompt,
                ratio=use_ratio,
                provider=target_provider,
                model=use_model,
                reference_image_bytes=ref_bytes,
                reference_mime=ref_mime,
            )
        except image_gen.ImageNotConfigured as exc:
            raise ApiError(str(exc), 50005, 503) from exc
        except image_gen.ImageGenError as exc:
            raise ApiError(str(exc), 50006, 502) from exc

    old_url = row.image_url
    row.image_url = res["url"]
    row.prompt = use_prompt
    row.ratio = res["ratio"]
    row.provider = res["provider"]
    row.model = res["model"]

    synced_shots = 0
    if payload.syncShots:
        shots = (
            db.query(StoryboardShot)
            .filter(
                (StoryboardShot.image == old_url)
                | (StoryboardShot.params.contains(f'"posterId": "{row.id}"'))
            )
            .all()
        )
        for s in shots:
            s.image = row.image_url
            try:
                p_obj = json.loads(s.params or "{}")
                if not isinstance(p_obj, dict):
                    p_obj = {}
            except json.JSONDecodeError:
                p_obj = {}
            p_obj["posterId"] = row.id
            p_obj["posterProvider"] = row.provider
            p_obj["posterModel"] = row.model
            # 底图更新后清除旧 AI 视频缓存，避免旧视频与新海报脱节
            for k in ("aiVideo", "aiProvider", "aiModel", "useProductImage"):
                p_obj.pop(k, None)
            s.params = json.dumps(p_obj, ensure_ascii=False)
            synced_shots += 1

    db.commit()
    db.refresh(row)
    return ok(
        {
            "poster": poster_to_dict(row),
            "syncedShots": synced_shots,
        },
        request,
    )


@router.post("/{poster_id}/chat-edit")
async def chat_edit_poster(
    poster_id: str,
    payload: PosterChatEditIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """Nano Banana 式对话改图：直接以当前这张海报为底图，按用户一句大白话精准微调。"""
    row = db.get(PosterAsset, poster_id)
    if not row:
        raise ApiError("海报不存在", 40442, 404)

    instruction = (payload.instruction or "").strip()
    if not instruction:
        raise ApiError("请输入你希望怎么修改这张图", 40045, 400)

    target_provider = image_gen.resolve_provider(
        payload.provider.strip() or (row.provider if row.provider != "local_real" else "") or None,
        payload.model.strip() or None,
    )
    if not image_gen.is_configured(target_provider):
        raise ApiError(image_gen.reason_unavailable(target_provider), 50005, 503)

    use_ratio = (payload.ratio or "").strip() or row.ratio or "3:4"
    use_model = (payload.model or "").strip() or image_gen.default_model(target_provider)

    # 默认直接基于当前这张海报做增量对话修改（像 Nano Banana 一样保留满意部分、只改要求改的地方）；
    # 若显式要求重换大场景且指定 useOriginalProduct=True，则回退商品原图重绘。
    ref_bytes: bytes | None = None
    ref_mime = "image/jpeg"
    if not payload.useOriginalProduct and row.image_url:
        cur_path = render.resolve_image(row.image_url)
        ref_bytes, ref_mime = render.load_image_bytes(cur_path)
    if not ref_bytes and row.product_id:
        prod = db.get(Product, row.product_id)
        if prod and prod.image:
            ref_bytes, ref_mime = render.load_image_bytes(render.resolve_image(prod.image))

    edit_prompt = (
        f"基于参考图中的这张海报进行精准修改（保留参考图中商品的真实外观、颜色、材质、轮廓比例以及未要求改动区域的构图与高级商业摄影质感）。"
        f"请严格按以下用户修改指令执行：{instruction}。"
        "精准中文排版规范：若涉及或保留中文文字，必须使用与背景形成高对比度的纯色扁平实心字体，笔画清晰锐利，严禁描边、外发光或立体艺术字，每个汉字完整准确无错漏，彻底去除任何原图残留促销角标与水印。"
    )

    try:
        res = await image_gen.generate(
            edit_prompt,
            ratio=use_ratio,
            provider=target_provider,
            model=use_model,
            reference_image_bytes=ref_bytes,
            reference_mime=ref_mime,
        )
    except image_gen.ImageNotConfigured as exc:
        raise ApiError(str(exc), 50005, 503) from exc
    except image_gen.ImageGenError as exc:
        raise ApiError(str(exc), 50006, 502) from exc

    row.image_url = res["url"]
    row.prompt = edit_prompt
    row.ratio = res["ratio"]
    row.provider = res["provider"]
    row.model = res["model"]
    db.commit()
    db.refresh(row)

    return ok(
        {
            "poster": poster_to_dict(row),
            "instruction": instruction,
            "message": "已按你的话完成对话改图",
        },
        request,
    )


@router.delete("/{poster_id}")
def delete_poster(poster_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(PosterAsset, poster_id)
    if not row:
        raise ApiError("海报不存在", 40442, 404)
    image_url = row.image_url
    db.delete(row)
    db.commit()
    if image_url.startswith("/uploads/poster-"):
        fpath = settings.UPLOAD_DIR / Path(image_url).name
        try:
            fpath.unlink(missing_ok=True)
        except OSError:
            pass
    return ok({"deleted": poster_id}, request)
