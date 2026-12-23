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
from app.schemas import PosterGenerateIn, PosterRegenerateIn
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
    poster_dicts = [poster_to_dict(p) for p in posters]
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
        ref_image = (
            (reference_image or "").strip()
            or (product.image if product and product.image else "")
            or (sb.cover if sb and sb.cover else "")
        )
        facts = json.loads(sb.facts or "[]") if sb and sb.facts else []
        if product and not facts:
            facts = [{"text": f"售价 {product.price:g} 元"}, {"text": f"平台 {product.platform}"}]

        target_provider = image_gen.resolve_provider(provider or None, model or None)
        target_model = (model or "").strip() or image_gen.default_model(target_provider)

        task.update(progress=10, note="正在识别商品实拍外观特征（免费视觉锚点）…")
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
                }
                for s in sorted(sb.shots, key=lambda x: x.seq)
            ]

        task.update(progress=18, note=f"正在锁定统一视觉圣经与 {count} 幕连贯故事线…")
        plan_meta = asyncio.run(
            poster_planner.plan_posters_with_meta(
                product_title=title,
                visual_anchor=visual_anchor,
                shots=shot_dicts or None,
                count=count,
                ratio=ratio,
                style=style,
                subject_lock=subject_lock,
            )
        )
        specs = plan_meta["posters"]
        task.update(
            storyTheme=plan_meta.get("storyTheme", ""),
            styleBible=plan_meta.get("styleBible", ""),
            subjectLock=plan_meta.get("subjectLock", subject_lock),
        )

        # 提前读取商品实拍图字节（供硅基流动 Qwen-Image-Edit / Google 参考图生图 / 实拍精修共用）
        ref_bytes: bytes | None = None
        ref_mime = "image/jpeg"
        if (lock_real_shots or target_provider in {"google", "siliconflow"}) and ref_image:
            ref_path = render.resolve_image(ref_image)
            ref_bytes, ref_mime = render.load_image_bytes(ref_path)

        batch_id = f"pb-{uuid.uuid4().hex[:10]}"
        created_rows: list[PosterAsset] = []
        errors: list[str] = []
        total = len(specs)
        real_count = 0

        for idx, spec in enumerate(specs, 1):
            use_real = (
                lock_real_shots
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
                task.update(
                    progress=20 + int((idx - 1) / max(total, 1) * 72),
                    note=f"[{target_provider}/{target_model}] 正在生成第 {idx}/{total} 张：{spec['role']} · {spec['title']}",
                )
            try:
                if use_real and ref_bytes:
                    mode = poster_composer.pick_mode(
                        spec.get("role", ""), spec.get("camera", ""), spec.get("seq", idx)
                    )
                    res = poster_composer.save_composed_poster(ref_bytes, ratio=ratio, mode=mode)
                    real_count += 1
                else:
                    res = asyncio.run(
                        image_gen.generate(
                            spec["prompt"],
                            ratio=ratio,
                            provider=target_provider,
                            model=target_model,
                            reference_image_bytes=ref_bytes,
                            reference_mime=ref_mime,
                        )
                    )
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
            f"已生成 {len(created_rows)}/{total} 张海报"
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
            "defaultCount": 5,
            "visionEnabled": settings.vision_configured,
            "visionModel": settings.LLM_VISION_MODEL,
            "reason": "" if configured else image_gen.reason_unavailable(active_provider),
            "note": (
                "默认使用智谱免费 CogView-3-Flash 生成 5 张差异化无文字商业海报，"
                "再按分镜智能派发给各镜头，配合免费 CogVideoX 图生视频或极速运镜出片。"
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
    limit: int = 40,
    db: Session = Depends(get_db),
):
    q = db.query(PosterAsset)
    if batch_id:
        q = q.filter(PosterAsset.batch_id == batch_id)
    elif storyboard_id and product_id:
        q = q.filter(
            (PosterAsset.storyboard_id == storyboard_id) | (PosterAsset.product_id == product_id)
        )
    elif storyboard_id:
        q = q.filter(PosterAsset.storyboard_id == storyboard_id)
    elif product_id:
        q = q.filter(PosterAsset.product_id == product_id)

    rows = (
        q.order_by(PosterAsset.created_at.desc(), PosterAsset.seq.asc())
        .limit(max(1, min(limit, 100)))
        .all()
    )
    ordered = sort_posters_by_batch_and_seq(rows)
    return ok([poster_to_dict(r) for r in ordered], request)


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

    count = max(1, min(int(payload.count or 5), 8))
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
        "note": "任务已提交，准备生成免费海报…",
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
        if target_provider in {"google", "siliconflow"}:
            ref_src = (payload.referenceImage or "").strip()
            if not ref_src and row.product_id:
                prod = db.get(Product, row.product_id)
                ref_src = prod.image if prod and prod.image else ""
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
