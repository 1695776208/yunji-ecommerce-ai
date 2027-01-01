"""分镜编辑器 API：保存 / 校验 / 渲染出片。"""
from __future__ import annotations

import json
import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, Request, UploadFile
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.db import SessionLocal, get_db
from app.models import PosterAsset, Product, Storyboard, StoryboardShot, VideoTask
from app.schemas import (
    ShotChatEditIn,
    ShotGeneratePosterIn,
    ShotOut,
    StoryboardDispatchPostersIn,
    StoryboardEnsureIn,
    StoryboardIn,
    StoryboardOut,
    ValidateFinding,
)
from app.services import image_gen, llm, poster_planner, rag, render, shot_writer, storage, validator

logger = logging.getLogger(__name__)
router = APIRouter(tags=["分镜"])


def _extract_director_bible(shots: list[StoryboardShot]) -> dict:
    """从任意镜头的 params.continuity 中提取全片导演视觉圣经，供前端与渲染层共用。"""
    for s in shots:
        try:
            p = json.loads(s.params or "{}")
        except json.JSONDecodeError:
            p = {}
        c = p.get("continuity") if isinstance(p, dict) else None
        if isinstance(c, dict) and any(
            c.get(k) for k in ("characterAnchor", "sceneAnchor", "realismStyle", "storyArc")
        ):
            return {
                "characterAnchor": str(c.get("characterAnchor") or ""),
                "sceneAnchor": str(c.get("sceneAnchor") or ""),
                "productAnchor": str(c.get("productAnchor") or ""),
                "realismStyle": str(c.get("realismStyle") or ""),
                "storyArc": str(c.get("storyArc") or ""),
            }
    return {}


def _to_dict(sb: Storyboard) -> dict:
    ordered = sorted(sb.shots, key=lambda x: x.seq)
    clean_ref = sb.cover if (sb.cover or "").strip().startswith("/uploads/clean-ref-") else ""
    return {
        "id": sb.id,
        "product_id": sb.product_id,
        "product_title": sb.product_title,
        "cover": sb.cover,
        "cleanRefImage": clean_ref,
        "status": sb.status,
        "ratio": sb.ratio,
        "voice": sb.voice,
        "facts": json.loads(sb.facts or "[]"),
        "notices": json.loads(sb.notices or "[]"),
        "directorBible": _extract_director_bible(ordered),
        "shots": [
            {
                "id": s.id,
                "seq": s.seq,
                "start": s.start,
                "duration": s.duration,
                "visual": s.visual,
                "image": s.image,
                "narration": s.narration,
                "caption": s.caption,
                "camera": s.camera,
                "transition": s.transition,
                "type": s.shot_type,
                "params": json.loads(s.params or "{}"),
            }
            for s in ordered
        ],
    }


@router.get("/storyboards")
def list_storyboards(request: Request, db: Session = Depends(get_db)):
    rows = db.query(Storyboard).order_by(Storyboard.updated_at.desc()).all()
    out = [
        {
            "id": r.id,
            "productTitle": r.product_title,
            "cover": r.cover,
            "status": r.status,
            "shotCount": len(r.shots),
            "duration": round(sum(s.duration for s in r.shots), 1),
            "updatedAt": r.updated_at.strftime("%Y-%m-%d %H:%M:%S") if r.updated_at else "",
        }
        for r in rows
    ]
    return ok(out, request)


@router.get("/storyboards/{sid}")
def get_storyboard(sid: str, request: Request, db: Session = Depends(get_db)):
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    return ok(_to_dict(sb), request)


@router.post("/storyboards/ensure")
def ensure_storyboard(
    payload: StoryboardEnsureIn, request: Request, db: Session = Depends(get_db)
):
    """取该商品的分镜：已存在就返回最近一个，否则用商品真实字段建一个空分镜。

    内容工厂「进入分镜编辑」依赖此接口，避免前端硬编码一个不存在的分镜 id。
    """
    product = db.get(Product, payload.productId) if payload.productId else None
    if payload.productId and not product:
        raise ApiError("商品不存在", 40420, 404)

    if product:
        existing = (
            db.query(Storyboard)
            .filter(Storyboard.product_id == product.id)
            .order_by(Storyboard.updated_at.desc())
            .first()
        )
        if existing:
            return ok(_to_dict(existing), request)

    facts: list[dict] = []
    if product:
        facts.append({"id": "f1", "text": f"售价 {product.price:g} 元"})
        facts.append({"id": "f2", "text": f"当前库存 {product.stock} 件"})
        if product.platform:
            facts.append({"id": "f3", "text": f"销售平台 {product.platform}"})

    sb = Storyboard(
        id=f"sb-{uuid.uuid4().hex[:10]}",
        product_id=product.id if product else "",
        product_title=product.title if product else "",
        cover=product.image if product else "",
        ratio="9:16",
        voice="zh-CN-XiaoxiaoNeural",
        facts=json.dumps(facts, ensure_ascii=False),
        notices=[],
        status="草稿",
    )
    sb.notices = "[]"
    db.add(sb)
    db.commit()
    db.refresh(sb)
    return ok(_to_dict(sb), request)


@router.post("/storyboards")
def create_storyboard(payload: StoryboardIn, request: Request, db: Session = Depends(get_db)):
    sb = Storyboard(
        id=f"sb-{uuid.uuid4().hex[:10]}",
        product_id=payload.product_id,
        product_title=payload.product_title,
        cover=payload.cover,
        ratio=payload.ratio,
        voice=payload.voice,
        facts=json.dumps(payload.facts, ensure_ascii=False),
        notices=json.dumps(payload.notices, ensure_ascii=False),
        status="草稿",
    )
    db.add(sb)
    for i, shot in enumerate(payload.shots):
        db.add(
            StoryboardShot(
                id=f"sh-{uuid.uuid4().hex[:8]}",
                storyboard_id=sb.id,
                seq=shot.seq if shot.seq is not None else i,
                start=shot.start,
                duration=shot.duration,
                visual=shot.visual,
                image=shot.image,
                narration=shot.narration,
                caption=shot.caption,
                camera=shot.camera,
                transition=shot.transition,
                shot_type=shot.type,
                params=json.dumps(shot.params, ensure_ascii=False),
            )
        )
    db.commit()
    db.refresh(sb)
    return ok(_to_dict(sb), request)


@router.put("/storyboards/{sid}")
def save_storyboard(sid: str, payload: StoryboardIn, request: Request, db: Session = Depends(get_db)):
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    sb.product_title = payload.product_title or sb.product_title
    sb.cover = payload.cover or sb.cover
    sb.ratio = payload.ratio
    sb.voice = payload.voice
    sb.facts = json.dumps(payload.facts, ensure_ascii=False)
    sb.notices = json.dumps(payload.notices, ensure_ascii=False)

    db.query(StoryboardShot).filter(StoryboardShot.storyboard_id == sid).delete()
    for i, shot in enumerate(payload.shots):
        db.add(
            StoryboardShot(
                id=shot.id or f"sh-{uuid.uuid4().hex[:8]}",
                storyboard_id=sid,
                seq=shot.seq if shot.seq is not None else i,
                start=shot.start,
                duration=shot.duration,
                visual=shot.visual,
                image=shot.image,
                narration=shot.narration,
                caption=shot.caption,
                camera=shot.camera,
                transition=shot.transition,
                shot_type=shot.type,
                params=json.dumps(shot.params, ensure_ascii=False),
            )
        )
    db.commit()
    db.refresh(sb)
    return ok(_to_dict(sb), request)


@router.post("/storyboards/{sid}/generate")
async def generate_storyboard(
    sid: str,
    request: Request,
    mode: str = "multi",
    duration: float = 15.0,
    style: str = "",
    db: Session = Depends(get_db),
):
    """AI 生成视频剧本：支持 mode=single（5/10/15s 原生多镜头商业大片）与 mode=multi（多镜分镜）。"""
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    if not llm.is_configured():
        raise ApiError(
            "未配置 LLM_API_KEY：请在 server/.env 填写后重启（剧本生成依赖真实大模型）",
            50001,
            503,
        )

    facts = json.loads(sb.facts or "[]")
    product = db.get(Product, sb.product_id) if sb.product_id else None
    prod_title = sb.product_title or (product.title if product else "")
    prod_desc = (product.description if product else "") or ""

    # 保留用户可能已手动上传到第 1 镜或封面的参考图
    existing_ref = ""
    if sb.shots:
        first_s = sorted(sb.shots, key=lambda s: s.seq)[0]
        if first_s.image and not first_s.image.startswith("data:"):
            existing_ref = first_s.image

    hits: list = []
    try:
        if (mode or "").strip().lower() == "single":
            # 把商品参考图传给 Qwen4-Max 多模态大脑，亲眼看图写出最贴合商品的 15s 商业大片剧本
            ref_src = existing_ref or (product.image if product and product.image else "") or (sb.cover or "")
            ref_path = render.resolve_image(ref_src) if ref_src else None
            ref_bytes, ref_mime = render.load_image_bytes(ref_path) if ref_path else (None, "image/jpeg")
            result = await shot_writer.write_one_shot(
                product_title=prod_title,
                product_description=prod_desc,
                facts=facts,
                ratio=sb.ratio,
                duration=duration,
                style=style,
                reference_image_bytes=ref_bytes,
                reference_mime=ref_mime,
            )
        else:
            try:
                hits = rag.search(db, f"{prod_title} 结构 钩子 卖点", top_k=4)
            except Exception as exc:  # noqa: BLE001
                logger.warning("storyboard RAG search degraded: %s", exc)
                hits = []
            result = await shot_writer.write_shots(
                product_title=prod_title,
                facts=facts,
                hits=hits,
                ratio=sb.ratio,
            )
    except llm.LLMNotConfigured as exc:
        raise ApiError(str(exc), 50001, 503) from exc
    except llm.LLMError as exc:
        raise ApiError(f"剧本生成失败：{exc}", 50002, 502) from exc

    db.query(StoryboardShot).filter(StoryboardShot.storyboard_id == sid).delete()
    for idx, shot in enumerate(result["shots"]):
        shot_img = shot["image"] or (existing_ref if idx == 0 else "")
        db.add(
            StoryboardShot(
                id=f"sh-{uuid.uuid4().hex[:8]}",
                storyboard_id=sid,
                seq=shot["seq"],
                start=shot["start"],
                duration=shot["duration"],
                visual=shot["visual"],
                image=shot_img,
                narration=shot["narration"],
                caption=shot["caption"],
                camera=shot["camera"],
                transition=shot["transition"],
                shot_type=shot["type"],
                params=json.dumps(shot["params"], ensure_ascii=False),
            )
        )
    sb.product_title = prod_title
    db.commit()
    db.refresh(sb)

    findings = validator.validate(_to_dict(sb))
    return ok(
        {
            **_to_dict(sb),
            "directorBible": result.get("directorBible") or _extract_director_bible(list(sb.shots)),
            "rationale": result["rationale"],
            "mode": mode,
            "seconds": result["seconds"],
            "citations": [{"title": h["title"], "score": h["score"]} for h in hits[:3]],
            "validate": {
                "passed": not validator.blocking(findings),
                "findings": [ValidateFinding(**f).model_dump() for f in findings],
            },
        },
        request,
    )


@router.post("/storyboards/{sid}/fill-narration")
async def fill_narration(sid: str, request: Request, db: Session = Depends(get_db)):
    """AI 补全话术：只填空的 visual / narration / caption。

    与 /generate 的区别：/generate 会**重写全部镜头**（覆盖用户编辑），
    这里**只补空字段**，镜头数量、顺序、时长、运镜、转场一律不动，用户填过的一个字都不改。
    """
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    if not llm.is_configured():
        raise ApiError(
            "未配置 LLM_API_KEY：请在 server/.env 填写后重启（补全话术依赖真实大模型）",
            50001,
            503,
        )

    data = _to_dict(sb)
    shots = data["shots"]
    if not shots:
        raise ApiError("分镜里没有镜头，先添加镜头再补全话术", 40030, 400)

    missing = [
        s["seq"]
        for s in shots
        if not (s["narration"] or "").strip() or not (s["caption"] or "").strip() or not (s["visual"] or "").strip()
    ]
    if not missing:
        findings = validator.validate(data)
        return ok(
            {
                **_to_dict(sb),
                "filled": 0,
                "rationale": "",
                "message": "所有镜头的文案都是完整的，无需补全",
                "validate": {
                    "passed": not validator.blocking(findings),
                    "findings": [ValidateFinding(**f).model_dump() for f in findings],
                },
            },
            request,
        )

    product = db.get(Product, sb.product_id) if sb.product_id else None
    hits = rag.search(db, f"{sb.product_title} 结构 钩子 卖点", top_k=4)

    try:
        result = await shot_writer.fill_missing(
            shots=shots,
            product_title=sb.product_title or (product.title if product else ""),
            facts=json.loads(sb.facts or "[]"),
            hits=hits,
            ratio=sb.ratio,
        )
    except llm.LLMNotConfigured as exc:
        raise ApiError(str(exc), 50001, 503) from exc
    except llm.LLMError as exc:
        raise ApiError(f"话术补全失败：{exc}", 50002, 502) from exc

    updates = result["updates"]
    changed = 0
    if updates:
        rows = {s.seq: s for s in sb.shots}
        for seq, patch in updates.items():
            row = rows.get(seq)
            if not row:
                continue
            # 二次保险：只写空字段，绝不覆盖用户已填内容
            for field_name, value in patch.items():
                if not value:
                    continue
                current = getattr(row, field_name, "") or ""
                if current.strip():
                    continue
                setattr(row, field_name, value)
                changed += 1
        db.commit()
        db.refresh(sb)

    findings = validator.validate(_to_dict(sb))
    return ok(
        {
            **_to_dict(sb),
            "filled": result["filled"],
            "changedFields": changed,
            "rationale": result["rationale"],
            "message": f"已补全 {result['filled']} 个镜头的文案" if result["filled"] else "模型没有返回可用文案，请重试",
            "validate": {
                "passed": not validator.blocking(findings),
                "findings": [ValidateFinding(**f).model_dump() for f in findings],
            },
        },
        request,
    )


@router.post("/storyboards/{sid}/validate")
def validate_storyboard(sid: str, request: Request, db: Session = Depends(get_db)):
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    findings = validator.validate(_to_dict(sb))
    return ok(
        {
            "passed": not validator.blocking(findings),
            "findings": [ValidateFinding(**f).model_dump() for f in findings],
        },
        request,
    )


def _render_task(
    task_id: str,
    visual_mode: str = "image",
    video_provider: str = "",
    video_model: str = "",
    use_product_image: str = "auto",
    bgm: str = "none",
    reuse_cached: bool = True,
    chain_frames: bool = True,
    audio_mode: str = "tts",
) -> None:
    db = SessionLocal()
    try:
        task = db.get(VideoTask, task_id)
        if task:
            render.render_task(
                db,
                task,
                visual_mode=visual_mode,
                video_provider=video_provider,
                video_model=video_model,
                use_product_image=use_product_image,
                bgm=bgm,
                reuse_cached=reuse_cached,
                chain_frames=chain_frames,
                audio_mode=audio_mode,
            )
    except Exception as exc:
        logger.exception("render task failed: %s", exc)
    finally:
        db.close()


@router.post("/storyboards/{sid}/dispatch-posters")
def dispatch_storyboard_posters(
    sid: str,
    payload: StoryboardDispatchPostersIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """把已生成的免费海报按分镜运镜与场景语义智能派发（或按 mapping 手动派发）到各镜头。"""
    from app.api.posters import apply_posters_to_storyboard

    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    if not sb.shots:
        raise ApiError("分镜里还没有镜头，请先生成分镜或添加镜头后再派发海报", 40032, 400)

    posters: list[PosterAsset] = []
    if payload.mapping:
        wanted_ids = list({pid for pid in payload.mapping.values() if pid})
        if wanted_ids:
            posters = db.query(PosterAsset).filter(PosterAsset.id.in_(wanted_ids)).all()
    elif payload.posterIds:
        posters = db.query(PosterAsset).filter(PosterAsset.id.in_(payload.posterIds)).all()
        order = {pid: idx for idx, pid in enumerate(payload.posterIds)}
        posters.sort(key=lambda p: order.get(p.id, 999))
    elif payload.batchId:
        posters = (
            db.query(PosterAsset)
            .filter(PosterAsset.batch_id == payload.batchId)
            .order_by(PosterAsset.seq.asc())
            .all()
        )
    else:
        # 自动取该分镜或同商品最新一批海报
        latest = (
            db.query(PosterAsset)
            .filter(
                (PosterAsset.storyboard_id == sb.id)
                | (PosterAsset.product_id == sb.product_id if sb.product_id else False)
            )
            .order_by(PosterAsset.created_at.desc())
            .first()
        )
        if latest and latest.batch_id:
            posters = (
                db.query(PosterAsset)
                .filter(PosterAsset.batch_id == latest.batch_id)
                .order_by(PosterAsset.seq.asc())
                .all()
            )
        elif latest:
            posters = [latest]

    if not posters:
        raise ApiError("暂无可派发的海报，请先点击「AI 生成 5 张免费海报」", 40443, 404)

    dispatched = apply_posters_to_storyboard(
        db,
        sb,
        posters,
        manual_mapping=payload.mapping or None,
        reset_ai_video=payload.resetAiVideo,
    )
    return ok(
        {
            **_to_dict(sb),
            "dispatched": dispatched,
        },
        request,
    )


@router.post("/storyboards/{sid}/shots/{shot_id}/generate-poster")
async def generate_storyboard_shot_poster(
    sid: str,
    shot_id: str,
    payload: ShotGeneratePosterIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """为单个分镜镜头单独生成一张免费海报并绑定到该镜（shot.image + shot.params）。"""
    from app.api.posters import poster_to_dict

    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    shot = (
        db.query(StoryboardShot)
        .filter(StoryboardShot.storyboard_id == sid, StoryboardShot.id == shot_id)
        .first()
    )
    if not shot:
        raise ApiError("镜头不存在", 40412, 404)

    target_provider = image_gen.resolve_provider(
        payload.provider.strip() or None, payload.model.strip() or None
    )
    if not image_gen.is_configured(target_provider):
        raise ApiError(image_gen.reason_unavailable(target_provider), 50005, 503)

    product = db.get(Product, sb.product_id) if sb.product_id else None
    facts = json.loads(sb.facts or "[]") if sb.facts else []
    use_ratio = (payload.ratio or "").strip() or sb.ratio or "9:16"
    use_model = (payload.model or "").strip() or image_gen.default_model(target_provider)

    prompt = (payload.prompt or "").strip()
    cam = render._normalize_camera(shot.camera)
    title = (shot.caption or shot.narration or f"第 {shot.seq} 镜海报")[:32]
    needs_product = True
    if not prompt:
        anchor_info = await poster_planner.extract_visual_anchor(
            product_title=sb.product_title or (product.title if product else ""),
            product_description=product.description if product else "",
            product_image=(product.image if product else "") or sb.cover,
            facts=facts,
        )
        specs = await poster_planner.plan_posters(
            product_title=sb.product_title or (product.title if product else "商品"),
            visual_anchor=anchor_info["anchorText"],
            shots=[
                {
                    "id": shot.id,
                    "seq": shot.seq,
                    "camera": shot.camera,
                    "visual": shot.visual,
                    "caption": shot.caption,
                    "narration": shot.narration,
                    "params": render._shot_params_dict(shot),
                }
            ],
            count=1,
            ratio=use_ratio,
            style=payload.style,
        )
        prompt = specs[0]["prompt"]
        title = specs[0]["title"] or title
        needs_product = bool(specs[0].get("needsProduct", True))

    ref_bytes: bytes | None = None
    ref_mime = "image/jpeg"
    if target_provider in {"dashscope", "google", "siliconflow"} and needs_product:
        prod_img = render._resolve_product_image(db, sb)
        ref_bytes, ref_mime = render.load_image_bytes(render.resolve_image(prod_img))

    try:
        res = await image_gen.generate(
            prompt,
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

    row = PosterAsset(
        id=f"ps-{uuid.uuid4().hex[:10]}",
        batch_id=f"pb-shot-{uuid.uuid4().hex[:8]}",
        product_id=sb.product_id or "",
        storyboard_id=sb.id,
        seq=shot.seq,
        role=f"镜{shot.seq}配图",
        camera=cam,
        title=title,
        prompt=prompt,
        image_url=res["url"],
        ratio=res["ratio"],
        provider=res["provider"],
        model=res["model"],
    )
    db.add(row)

    shot.image = row.image_url
    try:
        params = json.loads(shot.params or "{}")
        if not isinstance(params, dict):
            params = {}
    except json.JSONDecodeError:
        params = {}
    params["posterId"] = row.id
    params["posterRole"] = row.role
    params["posterTitle"] = row.title
    params["posterCamera"] = row.camera
    params["posterProvider"] = row.provider
    params["posterModel"] = row.model
    params["posterReason"] = "单镜独立生图"
    if payload.resetAiVideo:
        for k in ("aiVideo", "aiProvider", "aiModel", "useProductImage"):
            params.pop(k, None)
    shot.params = json.dumps(params, ensure_ascii=False)
    if not (sb.cover or "").strip():
        sb.cover = row.image_url

    db.commit()
    db.refresh(row)
    db.refresh(shot)
    return ok(
        {
            "shotId": shot.id,
            "seq": shot.seq,
            "imageUrl": shot.image,
            "params": params,
            "poster": poster_to_dict(row),
        },
        request,
    )


@router.post("/storyboards/{sid}/shots/{shot_id}/generate-video")
async def generate_storyboard_shot_video(
    sid: str,
    shot_id: str,
    request: Request,
    provider: str = "",
    model: str = "",
    use_product_image: str = "auto",
    chain_frames: bool = True,
    audio_mode: str = "tts",
    db: Session = Depends(get_db),
):
    """单镜独立 AI 生成画面：生成后自动写入 shot.params.aiVideo 缓存，便于预览与复用。"""
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    shot = (
        db.query(StoryboardShot)
        .filter(StoryboardShot.storyboard_id == sid, StoryboardShot.id == shot_id)
        .first()
    )
    if not shot:
        raise ApiError("镜头不存在", 40412, 404)

    from app.services import video_gen

    try:
        result = await render.generate_single_shot_video(
            db,
            sb,
            shot,
            provider=provider,
            model=model,
            use_product_image=use_product_image,
            chain_frames=chain_frames,
            audio_mode=audio_mode,
        )
    except video_gen.VideoNotConfigured as exc:
        raise ApiError(str(exc), 50003, 503) from exc
    except video_gen.VideoGenError as exc:
        raise ApiError(str(exc), 50004, 502) from exc

    return ok(result, request)


@router.delete("/storyboards/{sid}/shots/{shot_id}/ai-video")
def clear_storyboard_shot_video(
    sid: str,
    shot_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """清除单镜缓存的 AI 视频片段（整片渲染时会重新生成或退回商品图）。"""
    shot = (
        db.query(StoryboardShot)
        .filter(StoryboardShot.storyboard_id == sid, StoryboardShot.id == shot_id)
        .first()
    )
    if not shot:
        raise ApiError("镜头不存在", 40412, 404)

    try:
        params = json.loads(shot.params or "{}")
        if not isinstance(params, dict):
            params = {}
    except json.JSONDecodeError:
        params = {}
    for key in ("aiVideo", "aiProvider", "aiModel", "useProductImage"):
        params.pop(key, None)
    shot.params = json.dumps(params, ensure_ascii=False)
    db.commit()
    return ok({"shotId": shot.id, "params": params}, request)


@router.post("/storyboards/{sid}/shots/{shot_id}/upload-image")
async def upload_storyboard_shot_image(
    sid: str,
    shot_id: str,
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """为单个镜头上传本地实拍图/真人剧照作为首帧底图。"""
    from io import BytesIO
    from pathlib import Path
    from PIL import Image

    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    shot = (
        db.query(StoryboardShot)
        .filter(StoryboardShot.storyboard_id == sid, StoryboardShot.id == shot_id)
        .first()
    )
    if not shot:
        raise ApiError("镜头不存在", 40412, 404)

    raw = await file.read()
    if not raw:
        raise ApiError("图片文件为空", 40010, 400)
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    if len(raw) > limit:
        raise ApiError(f"图片超过 {settings.MAX_UPLOAD_MB}MB 上限", 40011, 400)

    try:
        probe = Image.open(BytesIO(raw))
        probe.load()
        fmt = (probe.format or "jpeg").lower()
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"无法识别图片文件：{exc}"[:200], 40012, 400) from exc

    ext = Path(file.filename or "").suffix.lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
        ext = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "bmp": ".bmp"}.get(fmt, ".jpg")
    if ext == ".jpeg":
        ext = ".jpg"

    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"poster-shot-{uuid.uuid4().hex[:12]}{ext}"
    (settings.UPLOAD_DIR / filename).write_bytes(raw)
    url = f"/uploads/{filename}"

    try:
        params = json.loads(shot.params or "{}")
        if not isinstance(params, dict):
            params = {}
    except json.JSONDecodeError:
        params = {}
    params["posterRole"] = "本地上传底图"
    params["posterProvider"] = "upload"
    params["posterTitle"] = (file.filename or "本地图片")[:32]
    for key in ("aiVideo", "aiProvider", "aiModel", "useProductImage", "usedPosterI2V"):
        params.pop(key, None)

    shot.image = url
    shot.params = json.dumps(params, ensure_ascii=False)
    if not (sb.cover or "").strip():
        sb.cover = url
    db.commit()
    db.refresh(shot)
    return ok(
        {"shotId": shot.id, "seq": shot.seq, "imageUrl": url, "params": params},
        request,
    )


@router.post("/storyboards/{sid}/shots/{shot_id}/upload-video")
async def upload_storyboard_shot_video(
    sid: str,
    shot_id: str,
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """为单个镜头上传本地实拍或外部生成的真人视频片段，整片合成自动复用并配音压字幕。"""
    from pathlib import Path

    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    shot = (
        db.query(StoryboardShot)
        .filter(StoryboardShot.storyboard_id == sid, StoryboardShot.id == shot_id)
        .first()
    )
    if not shot:
        raise ApiError("镜头不存在", 40412, 404)

    raw = await file.read()
    if not raw or len(raw) < 1024:
        raise ApiError("视频文件为空或过小", 40010, 400)
    max_video_bytes = 100 * 1024 * 1024
    if len(raw) > max_video_bytes:
        raise ApiError("单镜视频不能超过 100MB", 40011, 400)

    ext = Path(file.filename or "").suffix.lower()
    if ext not in {".mp4", ".mov", ".webm", ".m4v"}:
        raise ApiError("仅支持 MP4 / MOV / WEBM 视频格式", 40012, 400)

    settings.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"upload-shot-{uuid.uuid4().hex[:12]}{ext}"
    (settings.MEDIA_DIR / filename).write_bytes(raw)
    video_url = f"/media/{filename}"

    try:
        params = json.loads(shot.params or "{}")
        if not isinstance(params, dict):
            params = {}
    except json.JSONDecodeError:
        params = {}
    params["aiVideo"] = video_url
    params["aiProvider"] = "upload"
    params["aiModel"] = (file.filename or "本地实拍视频")[:40]
    params["useProductImage"] = False
    params["usedPosterI2V"] = False

    shot.params = json.dumps(params, ensure_ascii=False)
    db.commit()
    db.refresh(shot)
    return ok(
        {
            "shotId": shot.id,
            "seq": shot.seq,
            "videoUrl": video_url,
            "provider": "upload",
            "model": params["aiModel"],
            "bytes": len(raw),
            "params": params,
        },
        request,
    )


@router.post("/storyboards/{sid}/render")
def render_storyboard(
    sid: str,
    request: Request,
    tasks: BackgroundTasks,
    visual_mode: str = "image",
    video_provider: str = "",
    video_model: str = "",
    use_product_image: str = "auto",
    bgm: str = "none",
    reuse_cached: bool = True,
    chain_frames: bool = True,
    audio_mode: str = "tts",
    db: Session = Depends(get_db),
):
    """提交出片。

    `visual_mode`：
    - `image`（默认）：商品图 + 分镜运镜 + 转场 + 配音字幕 + 可选 BGM
    - `ai`：按每镜的画面描述调视频模型生成真实画面（支持多引擎、单镜缓存复用与可控并发）
    """
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)

    if visual_mode not in ("image", "ai"):
        raise ApiError("visualMode 只能是 image 或 ai", 40031, 400)
    if visual_mode == "ai":
        from app.services import video_gen

        target_provider = video_gen.resolve_provider(
            video_provider.strip() or None, video_model.strip() or None
        )
        # 若并非所有有画面的镜头都命中本地 AI 视频缓存，才强制要求引擎已配置
        all_cached = reuse_cached and bool(sb.shots) and all(
            (not (s.visual or "").strip() and not render._shot_has_poster(s))
            or render.resolve_media_video(
                render._shot_params_dict(s).get("aiVideo")
            )
            for s in sb.shots
        )
        if not all_cached and not video_gen.is_configured(target_provider):
            raise ApiError(
                "AI 画面模式需要视频模型：" + video_gen.reason_unavailable(target_provider),
                50003,
                503,
            )

    findings = validator.validate(_to_dict(sb))
    if validator.blocking(findings):
        return ok(
            {
                "blocked": True,
                "passed": False,
                "findings": [ValidateFinding(**f).model_dump() for f in findings],
                "message": "校验门禁拦截，修好后可再次出片",
            },
            request,
        )

    task = VideoTask(
        id=f"vt-{uuid.uuid4().hex[:10]}",
        storyboard_id=sb.id,
        product_title=sb.product_title,
        cover=sb.cover,
        status="生成中",
        progress=0,
        render_mode=visual_mode,
    )
    db.add(task)
    sb.status = "生成中"
    db.commit()

    tasks.add_task(
        _render_task,
        task.id,
        visual_mode,
        video_provider,
        video_model,
        use_product_image,
        bgm,
        reuse_cached,
        chain_frames,
        audio_mode,
    )
    return ok(
        {
            "taskId": task.id,
            "status": "生成中",
            "blocked": False,
            "visualMode": visual_mode,
            "videoProvider": video_provider,
            "audioMode": audio_mode,
            "bgm": bgm,
        },
        request,
    )


@router.post("/storyboards/{sid}/shots/{shot_id}/chat-edit")
async def chat_edit_storyboard_shot(
    sid: str,
    shot_id: str,
    payload: ShotChatEditIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """普通人零门槛对话改镜头：输入一句大白话，AI 自动同步优化本镜画面、口播、字幕与景别。"""
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    shot = next((s for s in sb.shots if s.id == shot_id), None)
    if not shot:
        raise ApiError("镜头不存在", 40412, 404)

    instruction = (payload.instruction or "").strip()
    if not instruction:
        raise ApiError("请告诉我你想怎么修改这个镜头", 40045, 400)

    director_bible = _extract_director_bible(list(sb.shots))
    is_one_shot = len(sb.shots) == 1
    reply = ""
    if llm.is_configured():
        if is_one_shot:
            sys_prompt = (
                "你是国际一线品牌 TVC 商业广告片总导演，正在帮普通商家用大白话微调一条「15秒/10秒原生多镜头商业宣传大片（音画一体，画面纯净无字幕、无额外旁白框）」。\n"
                "请严格按用户的修改意见，保留未要求改动的好内容，重写整条一体化商业大片脚本（visual，200-480字）：包含时间戳多镜头切换、产品核心材质与真实使用动作演示，"
                "并且**必须在各镜头中用中文双引号“...”直接写出清晰完整的中文商品讲解/口播台词**（画到哪讲到哪，严禁改成没有讲解的纯音乐哑剧，严禁要求画面出现字幕文字）。\n"
                "绝不出现「1688」「库存」「神器」等词，绝不使用广告法极限词（最/第一/顶级/国家级）。\n"
                '只输出标准 JSON：{"visual":"...","camera":"中景","needsProduct":true,"reply":"一句话友好汇报你帮用户改了什么"}'
            )
        else:
            sys_prompt = (
                "你是资深商业短视频导演与编剧，正在帮不懂专业剪辑术语的普通商家修改某一个分镜镜头。\n"
                "请结合用户的一句大白话修改要求、商品名称以及全片导演视觉圣经（保持同一主角、同一实拍环境与自然电影感），"
                "精准重写本镜头的画面描述（visual，80-160字，包含景别运镜、人物真实动作表情与商品互动、自然光影）、"
                "第一人称自然口语口播（narration，12-26字，口语自然像朋友安利）、屏幕字幕（caption，6-14字）和景别（camera：特写/中景/全景/俯拍）。\n"
                "绝不出现「1688」「库存」「爆款神器」等后台词，绝不使用广告法极限词（最/第一/顶级/国家级）。\n"
                '只输出标准 JSON：{"visual":"...","narration":"...","caption":"...","camera":"中景","needsProduct":true,"reply":"一句话友好汇报你帮用户改了什么"}'
            )
        user_prompt = (
            f"【商品名称】{sb.product_title or '电商商品'}\n"
            f"【全片导演视觉圣经】{json.dumps(director_bible, ensure_ascii=False) if director_bible else '自然真实生活/办公实拍风格'}\n"
            f"【当前{'一镜到底' if is_one_shot else f'第 {shot.seq} 镜'}原内容】\n"
            f"- 景别：{shot.camera}\n"
            f"- 画面：{shot.visual}\n"
            f"- 口播：{shot.narration}\n"
            f"- 字幕：{shot.caption}\n\n"
            f"【用户大白话修改要求】{instruction}"
        )
        try:
            if is_one_shot:
                data, _ = await shot_writer.call_qwen_director_json(
                    sys_prompt,
                    user_prompt,
                    temperature=0.55,
                    max_tokens=1200,
                )
            else:
                data = await llm.chat_json(
                    [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    temperature=0.5,
                    max_tokens=1100,
                )
            if str(data.get("visual") or "").strip():
                shot.visual = str(data["visual"]).strip()[:560]
            if is_one_shot:
                shot.narration = ""
                shot.caption = ""
            else:
                if str(data.get("narration") or "").strip():
                    shot.narration = str(data["narration"]).strip()[:150]
                if str(data.get("caption") or "").strip():
                    shot.caption = str(data["caption"]).strip()[:60]
            if str(data.get("camera") or "").strip():
                shot.camera = render._normalize_camera(str(data["camera"]))
            reply = str(data.get("reply") or "").strip() or f"已按「{instruction[:24]}」优化剧本画面与口播"
            # 更新连续性标记并清理旧 AI 视频缓存，避免旧视频与新指令不符
            try:
                p_obj = json.loads(shot.params or "{}")
                if not isinstance(p_obj, dict):
                    p_obj = {}
            except json.JSONDecodeError:
                p_obj = {}
            if isinstance(data.get("needsProduct"), bool):
                cont = p_obj.get("continuity") if isinstance(p_obj.get("continuity"), dict) else {}
                cont["needsProduct"] = data["needsProduct"]
                p_obj["continuity"] = cont
            for k in ("aiVideo", "aiProvider", "aiModel", "useProductImage"):
                p_obj.pop(k, None)
            shot.params = json.dumps(p_obj, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            logger.warning("chat_edit_storyboard_shot LLM fallback: %s", exc)
            shot.visual = f"{(shot.visual or '').strip()}；按要求调整：{instruction}"[:280]
            reply = f"已把你的要求写入第 {shot.seq} 镜画面描述"
    else:
        shot.visual = f"{(shot.visual or '').strip()}；按要求调整：{instruction}"[:280]
        reply = f"已把你的要求写入第 {shot.seq} 镜画面描述"

    db.commit()
    db.refresh(sb)
    return ok(
        {
            **_to_dict(sb),
            "editedShotId": shot.id,
            "reply": reply,
        },
        request,
    )


@router.get("/video-tasks")
def list_tasks(request: Request, db: Session = Depends(get_db)):
    rows = db.query(VideoTask).order_by(VideoTask.created_at.desc()).limit(50).all()
    return ok(
        [
            {
                "id": r.id,
                "storyboardId": r.storyboard_id,
                "productTitle": r.product_title,
                "cover": r.cover,
                "status": r.status,
                "progress": r.progress,
                "duration": r.duration,
                "output": storage.resolve_media_url(r.output_path, "media", inline_web=True) if r.output_path else "",
                "renderMode": r.render_mode or "",
                "error": r.error_msg,
                "createdAt": r.created_at.strftime("%Y-%m-%d %H:%M:%S") if r.created_at else "",
            }
            for r in rows
        ],
        request,
    )


@router.get("/video-tasks/{tid}")
def get_task(tid: str, request: Request, db: Session = Depends(get_db)):
    r = db.get(VideoTask, tid)
    if not r:
        raise ApiError("任务不存在", 40411, 404)
    return ok(
        {
            "id": r.id,
            "status": r.status,
            "progress": r.progress,
            "duration": r.duration,
            "output": storage.resolve_media_url(r.output_path, "media", inline_web=True) if r.output_path else "",
            "renderMode": r.render_mode or "",
            "error": r.error_msg,
            "note": r.note,
        },
        request,
    )
