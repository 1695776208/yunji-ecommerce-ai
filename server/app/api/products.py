"""商品与库存。"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok, page
from app.config import settings
from app.db import get_db
from app.models import MiniProgramShowcase, Product
from app.schemas import ProductCreate, ProductOut, ProductUpdate
from app.services import excel_import

router = APIRouter(prefix="/products", tags=["商品"])


@router.get("")
def list_products(
    request: Request,
    platform: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    page_no: int = Query(1, alias="page", ge=1),
    size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
):
    q = db.query(Product)
    if platform:
        q = q.filter(Product.platform == platform)
    if status:
        q = q.filter(Product.status == status)
    if keyword:
        q = q.filter(Product.title.like(f"%{keyword}%"))
    total = q.count()
    rows = q.order_by(Product.created_at.desc()).offset((page_no - 1) * size).limit(size).all()
    items = [ProductOut.model_validate(r).model_dump() for r in rows]
    return ok(page(items, total, page_no, size), request)


@router.post("")
def create_product(payload: ProductCreate, request: Request, db: Session = Depends(get_db)):
    product = Product(id=f"p-{uuid.uuid4().hex[:10]}", **payload.model_dump())
    db.add(product)
    db.commit()
    db.refresh(product)
    return ok(ProductOut.model_validate(product).model_dump(), request)


@router.put("/{product_id}")
def update_product(
    product_id: str, payload: ProductUpdate, request: Request, db: Session = Depends(get_db)
):
    product = db.get(Product, product_id)
    if not product:
        raise ApiError("商品不存在", 40401, 404)
    data = payload.model_dump(exclude_unset=True)
    if "title" in data and not str(data["title"]).strip():
        raise ApiError("标题不能为空")
    for key, value in data.items():
        setattr(product, key, value)
    db.commit()
    db.refresh(product)
    return ok(ProductOut.model_validate(product).model_dump(), request)


@router.patch("/{product_id}/status")
def update_status(
    product_id: str, status: str, request: Request, db: Session = Depends(get_db)
):
    product = db.get(Product, product_id)
    if not product:
        raise ApiError("商品不存在", 40401, 404)
    if status not in ("在售", "下架"):
        raise ApiError("状态只能是 在售 / 下架")
    product.status = status
    db.commit()
    return ok(ProductOut.model_validate(product).model_dump(), request)


@router.get("/summary")
def summary(request: Request, db: Session = Depends(get_db)):
    total = db.query(func.count(Product.id)).scalar() or 0
    on_sale = db.query(func.count(Product.id)).filter(Product.status == "在售").scalar() or 0
    stock = db.query(func.coalesce(func.sum(Product.stock), 0)).scalar() or 0
    low = db.query(func.count(Product.id)).filter(Product.stock < 20).scalar() or 0
    return ok(
        {"total": total, "onSale": on_sale, "totalStock": int(stock), "lowStock": low},
        request,
    )


# ---------- Excel 一键导入 ----------
MAX_EXCEL_MB = 20
PREVIEW_LIMIT = 50


async def _read_excel(file: UploadFile) -> bytes:
    name = (file.filename or "").lower()
    if not name.endswith((".xlsx", ".xlsm")):
        raise ApiError(
            "只支持 .xlsx 格式；如果是 .xls 旧格式或 .csv，请先在 Excel 里另存为 .xlsx",
            40020,
            400,
        )
    raw = await file.read()
    if not raw:
        raise ApiError("文件是空的", 40021, 400)
    if len(raw) > MAX_EXCEL_MB * 1024 * 1024:
        raise ApiError(f"表格超过 {MAX_EXCEL_MB}MB 上限", 40022, 400)
    return raw


def _row_brief(row: excel_import.ParsedRow) -> dict:
    return {
        "rowNo": row.row_no,
        "title": row.title,
        "externalId": row.external_id,
        "sourceUrl": row.source_url,
        "imageUrl": row.image_url,
        "cost": row.cost,
        "stock": row.stock,
        "sales": row.sales,
        "supplier": row.supplier,
        "extra": row.extra,
        "problems": row.problems,
    }


@router.post("/import/preview")
async def import_preview(request: Request, file: UploadFile = File(...)):
    """只解析不落库：让用户先确认字段映射对不对，再决定要不要导入。"""
    raw = await _read_excel(file)
    try:
        sheet = excel_import.parse_workbook(raw)
    except excel_import.ImportError_ as exc:
        raise ApiError(str(exc), 40023, 400) from exc

    return ok(
        {
            "sheetName": sheet.sheet_name,
            "totalRows": len(sheet.rows),
            "headers": sheet.headers,
            "mapping": sheet.mapping,
            "unmapped": sheet.unmapped,
            "missingRequired": sheet.missing_required,
            "warnings": sheet.warnings,
            "canImport": not sheet.missing_required,
            "rows": [_row_brief(r) for r in sheet.rows[:PREVIEW_LIMIT]],
        },
        request,
    )


@router.post("/import")
async def import_products(
    request: Request,
    file: UploadFile = File(...),
    markup: float = Form(0.0),
    default_stock: int = Form(0),
    status: str = Form("下架"),
    platform: str = Form("1688"),
    on_conflict: str = Form("skip"),
    download_images: bool = Form(True),
    db: Session = Depends(get_db),
):
    """一键导入。

    - markup：售价 = 拿货价 × (1 + markup)。默认 0，即售价等于拿货价，**不做任何凭空加价**。
    - default_stock：表里没有库存列时使用的库存值，默认 0（不编造库存）。
    - on_conflict：skip（默认，保护手工改过的数据）/ update（用表格覆盖）。
    - download_images：把 1688 主图下载到本地，避免图床防盗链导致前台裂图。
    """
    if on_conflict not in ("skip", "update"):
        raise ApiError("on_conflict 只能是 skip 或 update", 40024, 400)
    if status not in ("在售", "下架"):
        raise ApiError("status 只能是 在售 或 下架", 40025, 400)
    if markup < 0 or markup > 10:
        raise ApiError("加价率需在 0 ~ 10（10 即 1000%）之间", 40026, 400)
    if default_stock < 0:
        raise ApiError("默认库存不能为负", 40027, 400)

    raw = await _read_excel(file)
    try:
        sheet = excel_import.parse_workbook(raw)
    except excel_import.ImportError_ as exc:
        raise ApiError(str(exc), 40023, 400) from exc

    if sheet.missing_required:
        raise ApiError(
            "表格缺少必需列：" + "、".join(sheet.missing_required) + "，无法导入",
            40028,
            400,
        )

    batch = excel_import.new_batch_id()
    items: list[dict] = []
    created = updated = skipped = failed = 0
    image_ok = image_failed = 0

    for row in sheet.rows:
        # 标题或价格缺失 → 这一行无法建品，如实记为失败
        if not row.title or row.problems and any("价格" in p for p in row.problems):
            failed += 1
            items.append(
                {
                    "rowNo": row.row_no,
                    "title": row.title,
                    "externalId": row.external_id,
                    "action": "failed",
                    "reason": "；".join(row.problems) or "标题为空",
                }
            )
            continue

        # 判重：外部唯一键优先，其次链接，最后标题
        existing = None
        if row.external_id:
            existing = db.query(Product).filter(Product.external_id == row.external_id).first()
        if existing is None and row.source_url:
            existing = db.query(Product).filter(Product.source_url == row.source_url).first()
        if existing is None:
            existing = (
                db.query(Product)
                .filter(Product.title == row.title, Product.external_id == "")
                .first()
            )

        if existing and on_conflict == "skip":
            skipped += 1
            items.append(
                {
                    "rowNo": row.row_no,
                    "title": row.title,
                    "externalId": row.external_id,
                    "action": "skipped",
                    "reason": f"已存在（{existing.id}），按 skip 策略跳过",
                    "productId": existing.id,
                }
            )
            continue

        image_note = ""
        image = ""
        if download_images and row.image_url:
            image, image_note = await excel_import.download_image(
                row.image_url, settings.UPLOAD_DIR
            )
            if image:
                image_ok += 1
            else:
                image_failed += 1
                image = row.image_url  # 下载失败就保留远程链接，至少前台还能显示
        elif row.image_url:
            image = row.image_url

        price = round(row.cost * (1 + markup), 2)
        stock = row.stock if row.stock is not None else default_stock

        target = existing or Product(id=f"p-{uuid.uuid4().hex[:10]}")
        target.title = row.title
        target.image = image or target.image or ""
        target.platform = platform
        target.price = price
        target.cost = row.cost
        target.stock = stock
        target.sales = row.sales
        target.status = status
        target.source = "表格导入"
        target.external_id = row.external_id
        target.source_url = row.source_url
        target.supplier = row.supplier
        target.extra = excel_import.dump_extra(row.extra)
        # 已有商品被覆盖时不改批次号，否则撤销会误删老数据
        if existing is None:
            target.import_batch = batch
        db.add(target)
        db.flush()

        if existing:
            updated += 1
            action, reason = "updated", f"覆盖已有商品 {existing.id}"
        else:
            created += 1
            action, reason = "created", ""

        items.append(
            {
                "rowNo": row.row_no,
                "title": row.title,
                "externalId": row.external_id,
                "action": action,
                "reason": reason,
                "productId": target.id,
                "image": target.image,
                "imageNote": image_note,
                "price": price,
                "stock": stock,
            }
        )

    db.commit()

    return ok(
        {
            "batch": batch,
            "total": len(sheet.rows),
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "failed": failed,
            "imageOk": image_ok,
            "imageFailed": image_failed,
            "items": items,
            "warnings": sheet.warnings,
            "unmapped": sheet.unmapped,
        },
        request,
    )


@router.delete("/import/{batch}")
def undo_import(batch: str, request: Request, db: Session = Depends(get_db)):
    """撤销某次导入：只删该批次新建的商品，不动之前就存在的。"""
    rows = db.query(Product).filter(Product.import_batch == batch).all()
    if not rows:
        raise ApiError("该批次没有可撤销的商品（可能已被撤销过）", 40402, 404)
    titles = [r.title for r in rows]
    for row in rows:
        db.delete(row)
    db.commit()
    return ok({"batch": batch, "deleted": len(titles), "titles": titles}, request)


@router.get("/{product_id}")
def get_product(product_id: str, request: Request, db: Session = Depends(get_db)):
    """单商品详情：小程序详情页与深链直接按 id 取，并自动附带已一键同步的爆款海报与讲解视频。"""
    product = db.get(Product, product_id)
    if not product:
        raise ApiError("商品不存在", 40401, 404)
    data = ProductOut.model_validate(product).model_dump()
    showcases = (
        db.query(MiniProgramShowcase)
        .filter(
            MiniProgramShowcase.product_id == product_id,
            MiniProgramShowcase.status == "已上架",
        )
        .order_by(MiniProgramShowcase.sort_order.desc(), MiniProgramShowcase.created_at.desc())
        .all()
    )
    seen_posters: set[str] = set()
    posters_out: list[dict] = []
    seen_videos: set[str] = set()
    videos_out: list[dict] = []
    for s in showcases:
        if s.media_type == "poster" and s.media_url not in seen_posters:
            seen_posters.add(s.media_url)
            posters_out.append(
                {
                    "id": s.id,
                    "title": s.title,
                    "mediaUrl": s.media_url,
                    "coverUrl": s.cover_url or s.media_url,
                    "placement": s.placement,
                }
            )
        elif s.media_type == "video" and s.media_url not in seen_videos:
            seen_videos.add(s.media_url)
            videos_out.append(
                {
                    "id": s.id,
                    "title": s.title,
                    "mediaUrl": s.media_url,
                    "coverUrl": s.cover_url or product.image or "",
                    "placement": s.placement,
                }
            )
    data["showcasePosters"] = posters_out
    data["showcaseVideos"] = videos_out
    return ok(data, request)
