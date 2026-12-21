"""AI 内容工厂 API：异步任务 + 轮询（前端 client 超时 15s，不能同步等 LLM）。"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, File, Request, UploadFile
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.config import settings
from app.db import SessionLocal, get_db
from app.models import Product
from app.schemas import ContentGenerateIn
from app.services import content_factory, image_analysis, llm, rag, vision

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/content", tags=["内容工厂"])

TASKS: dict[str, dict] = {}


def _run(task_id: str, product_id: str, platforms: list[str], tone: str) -> None:
    TASKS[task_id].update(status="生成中", progress=10)
    db = SessionLocal()
    try:
        product = db.get(Product, product_id)
        if not product:
            TASKS[task_id].update(status="失败", error="商品不存在")
            return
        product_dict = {
            "title": product.title,
            "price": product.price,
            "cost": product.cost,
            "stock": product.stock,
            "platform": product.platform,
            "source": product.source,
        }
        TASKS[task_id]["progress"] = 30

        def search_fn(q: str):
            return rag.search(db, q, top_k=4)

        results = asyncio.run(
            content_factory.generate_all(product_dict, platforms, tone, search_fn)
        )
        TASKS[task_id].update(
            status="已完成", progress=100, results=results, finishedAt=datetime.now().isoformat()
        )
    except llm.LLMNotConfigured as exc:
        TASKS[task_id].update(status="失败", error=str(exc), progress=0)
    except Exception as exc:
        logger.exception("content task failed: %s", exc)
        TASKS[task_id].update(status="失败", error=str(exc)[:300], progress=0)
    finally:
        db.close()


@router.post("/generate")
def generate(
    payload: ContentGenerateIn,
    request: Request,
    tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    if not db.get(Product, payload.productId):
        raise ApiError("商品不存在", 40430, 404)
    if not llm.is_configured():
        raise ApiError(
            "未配置 LLM_API_KEY：请在 server/.env 填写后重启（M4 生成依赖真实大模型）",
            50001,
            503,
        )
    task_id = f"ct-{uuid.uuid4().hex[:10]}"
    TASKS[task_id] = {
        "id": task_id,
        "status": "排队中",
        "progress": 0,
        "platforms": payload.platforms,
        "results": [],
        "error": "",
        "createdAt": datetime.now().isoformat(),
    }
    tasks.add_task(_run, task_id, payload.productId, payload.platforms, payload.tone)
    return ok({"taskId": task_id, "status": "排队中"}, request)


@router.get("/tasks/{task_id}")
def get_task(task_id: str, request: Request):
    task = TASKS.get(task_id)
    if not task:
        raise ApiError("任务不存在或已过期", 40431, 404)
    return ok(task, request)


@router.get("/history")
def history(request: Request):
    rows = sorted(TASKS.values(), key=lambda x: x.get("createdAt", ""), reverse=True)
    return ok(rows[:30], request)


@router.post("/analyze-image")
async def analyze_image(request: Request, file: UploadFile = File(...)):
    """商品图解析：只输出从像素算得出的客观特征。

    语义标签（品类 / 材质 / 结构）需要多模态模型，未接入时返回空列表 + 原因，
    绝不返回写死的假标签。
    """
    raw = await file.read()
    if not raw:
        raise ApiError("文件为空", 40010, 400)
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    if len(raw) > limit:
        raise ApiError(f"图片超过 {settings.MAX_UPLOAD_MB}MB 上限", 40011, 400)

    try:
        result = image_analysis.analyze(raw)
    except ValueError as exc:
        raise ApiError(str(exc), 40012, 400) from exc

    # 语义标签：仅在多模态模型可用时调用；否则如实说明原因，不编造
    if vision.is_configured():
        try:
            sem = await vision.describe(raw, file.content_type or "image/jpeg")
            result["semanticTags"] = sem["tags"]
            result["semanticReason"] = ""
            result["semanticDetail"] = sem
        except llm.LLMError as exc:
            result["semanticReason"] = f"多模态模型调用失败：{exc}"
    else:
        result["semanticReason"] = vision.reason_unavailable()
    return ok(result, request)
