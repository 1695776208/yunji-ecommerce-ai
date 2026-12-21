"""分镜编辑器 API：保存 / 校验 / 渲染出片。"""
from __future__ import annotations

import json
import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.db import SessionLocal, get_db
from app.models import PosterAsset, Product, Storyboard, StoryboardShot, VideoTask
from app.schemas import (
    ShotGeneratePosterIn,
    ShotOut,
    StoryboardDispatchPostersIn,
    StoryboardEnsureIn,
    StoryboardIn,
    StoryboardOut,
    ValidateFinding,
)
from app.services import image_gen, llm, poster_planner, rag, render, shot_writer, validator

logger = logging.getLogger(__name__)
router = APIRouter(tags=["分镜"])


def _to_dict(sb: Storyboard) -> dict:
    return {
        "id": sb.id,
        "product_id": sb.product_id,
        "product_title": sb.product_title,
        "cover": sb.cover,
        "status": sb.status,
        "ratio": sb.ratio,
        "voice": sb.voice,
        "facts": json.loads(sb.facts or "[]"),
        "notices": json.loads(sb.notices or "[]"),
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
            for s in sb.shots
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
async def generate_storyboard(sid: str, request: Request, db: Session = Depends(get_db)):
    """AI 重写分镜：RAG 召回爆款结构 → LLM 出分镜 → 落库 → 立即过门禁。"""
    sb = db.get(Storyboard, sid)
    if not sb:
        raise ApiError("分镜不存在", 40410, 404)
    if not llm.is_configured():
        raise ApiError(
            "未配置 LLM_API_KEY：请在 server/.env 填写后重启（分镜生成依赖真实大模型）",
            50001,
            503,
        )

    facts = json.loads(sb.facts or "[]")
    product = db.get(Product, sb.product_id) if sb.product_id else None
    # 爆款结构参考：按商品标题召回，拿不到就用标题+品类的泛化查询
    hits = rag.search(db, f"{sb.product_title} 结构 钩子 卖点", top_k=4)

    try:
        result = await shot_writer.write_shots(
            product_title=sb.product_title or (product.title if product else ""),
            facts=facts,
            hits=hits,
            ratio=sb.ratio,
        )
    except llm.LLMNotConfigured as exc:
        raise ApiError(str(exc), 50001, 503) from exc
    except llm.LLMError as exc:
        raise ApiError(f"分镜生成失败：{exc}", 50002, 502) from exc

    db.query(StoryboardShot).filter(StoryboardShot.storyboard_id == sid).delete()
    for shot in result["shots"]:
        db.add(
            StoryboardShot(
                id=f"sh-{uuid.uuid4().hex[:8]}",
                storyboard_id=sid,
                seq=shot["seq"],
                start=shot["start"],
                duration=shot["duration"],
                visual=shot["visual"],
                image=shot["image"],
                narration=shot["narration"],
                caption=shot["caption"],
                camera=shot["camera"],
                transition=shot["transition"],
                shot_type=shot["type"],
                params=json.dumps(shot["params"], ensure_ascii=False),
            )
        )
    sb.product_title = sb.product_title or (product.title if product else "")
    db.commit()
    db.refresh(sb)

    findings = validator.validate(_to_dict(sb))
    return ok(
        {
            **_to_dict(sb),
            "rationale": result["rationale"],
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
                }
            ],
            count=1,
            ratio=use_ratio,
            style=payload.style,
        )
        prompt = specs[0]["prompt"]
        title = specs[0]["title"] or title

    ref_bytes: bytes | None = None
    ref_mime = "image/jpeg"
    if target_provider == "google":
        prod_img = (product.image if product else "") or sb.cover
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
    )
    return ok(
        {
            "taskId": task.id,
            "status": "生成中",
            "blocked": False,
            "visualMode": visual_mode,
            "videoProvider": video_provider,
            "bgm": bgm,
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
                "output": f"/media/{r.output_path}" if r.output_path else "",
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
            "output": f"/media/{r.output_path}" if r.output_path else "",
            "renderMode": r.render_mode or "",
            "error": r.error_msg,
            "note": r.note,
        },
        request,
    )
