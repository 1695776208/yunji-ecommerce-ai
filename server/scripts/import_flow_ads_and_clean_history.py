"""清空所有历史垃圾生成记录（海报 / 视频任务 / 分镜 / 橱窗 + 废弃媒体文件），并导入 Google Flow 精品海报（每品 3 张）与真人中文口播宣传片（每品 1 条）。

绝不触碰 94 件商品的原始图片（仅清理 poster-* / clean-ref-* / flow-poster-* 及 data/media/*.mp4）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.config import settings
from app.db import SessionLocal
from app.models import (
    MiniProgramShowcase,
    PosterAsset,
    Product,
    Storyboard,
    StoryboardShot,
    VideoTask,
)

FLOW_ROOT = BASE_DIR / "data" / "flow_ads"
MANIFEST_PATH = FLOW_ROOT / "manifest.json"
_GEMINI_AD_ENV = os.getenv("GEMINI_AD_DIR", "").strip()
GEMINI_AD_DIR = Path(_GEMINI_AD_ENV) if _GEMINI_AD_ENV else None

PRODUCT_FOLDER_NAMES: dict[str, str] = {
    "p-002": "316不锈钢保温杯",
    "p-387dc56bad": "办公室午睡枕",
    "p-006": "大容量防泼水通勤包",
}


def _sync_to_gemini_ad_dir(prod_id: str, item: dict) -> int:
    """若配置了 GEMINI_AD_DIR 环境变量，则将 Flow 生成的海报与视频同步归档一份到该目录下。"""
    if not GEMINI_AD_DIR:
        return 0
    folder_name = PRODUCT_FOLDER_NAMES.get(prod_id) or prod_id
    out_dir = GEMINI_AD_DIR / folder_name
    out_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for p_info in item.get("posters", []):
        src = FLOW_ROOT / p_info["file"]
        if src.exists():
            dst = out_dir / f"海报{p_info['seq']}_{p_info['role']}.jpg"
            shutil.copy2(src, dst)
            copied += 1
    v_info = item.get("video") or {}
    v_src = FLOW_ROOT / v_info.get("file", "")
    if v_src.exists():
        dst_v = out_dir / f"{folder_name}_Flow口播宣传片.mp4"
        shutil.copy2(v_src, dst_v)
        copied += 1
    return copied


def _cleanup_old_generated_files(keep_product_images: set[str]) -> tuple[int, int]:
    removed_media = 0
    if settings.MEDIA_DIR.exists():
        for p in settings.MEDIA_DIR.iterdir():
            if p.is_file() and p.suffix.lower() in {".mp4", ".webm", ".mov", ".jpg", ".png", ".mp3", ".wav"}:
                try:
                    p.unlink()
                    removed_media += 1
                except OSError:
                    pass

    removed_posters = 0
    if settings.UPLOAD_DIR.exists():
        for p in settings.UPLOAD_DIR.iterdir():
            if not p.is_file():
                continue
            url = f"/uploads/{p.name}"
            if url in keep_product_images:
                continue
            if p.name.startswith(("poster-", "clean-ref-", "flow-poster-")):
                try:
                    p.unlink()
                    removed_posters += 1
                except OSError:
                    pass
    return removed_media, removed_posters


def main() -> None:
    if not MANIFEST_PATH.exists():
        raise FileNotFoundError(f"找不到 Flow 资产清单：{MANIFEST_PATH}")

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    products_cfg: dict = manifest.get("products") or {}

    db = SessionLocal()
    try:
        keep_imgs = {
            (p.image or "").strip()
            for p in db.query(Product).all()
            if (p.image or "").strip()
        }

        # 1. 彻底清空所有历史垃圾生成记录
        del_showcases = db.query(MiniProgramShowcase).delete(synchronize_session=False)
        del_posters = db.query(PosterAsset).delete(synchronize_session=False)
        del_vtasks = db.query(VideoTask).delete(synchronize_session=False)
        del_shots = db.query(StoryboardShot).delete(synchronize_session=False)
        del_sbs = db.query(Storyboard).delete(synchronize_session=False)
        db.commit()

        removed_media, removed_posters = _cleanup_old_generated_files(keep_imgs)
        print(
            f"[CLEAN] Deleted DB rows: posters={del_posters}, video_tasks={del_vtasks}, "
            f"storyboards={del_sbs}, shots={del_shots}, showcases={del_showcases} | "
            f"disk files: media={removed_media}, posters={removed_posters}",
            flush=True,
        )

        # 2. 导入每个商品的 3 张 Flow 商业海报 + 1 条 Flow 真人中文口播宣传片 + 同步微信小程序橱窗
        imported_posters = 0
        imported_videos = 0
        imported_showcases = 0

        sort_base = 300
        for prod_id, item in products_cfg.items():
            product = db.get(Product, prod_id)
            if not product:
                print(f"[WARN] Product {prod_id} not found in DB, skipping", flush=True)
                continue

            synced_files = _sync_to_gemini_ad_dir(prod_id, item)
            if synced_files and GEMINI_AD_DIR:
                print(f"[ARCHIVE] Synced {synced_files} Flow files -> {GEMINI_AD_DIR / (PRODUCT_FOLDER_NAMES.get(prod_id) or prod_id)}", flush=True)

            batch_id = f"flow-{prod_id}"
            poster_urls: list[str] = []
            for p_info in item.get("posters", []):
                src = FLOW_ROOT / p_info["file"]
                if not src.exists():
                    print(f"[WARN] Missing poster file {src}", flush=True)
                    continue
                dst_name = f"flow-poster-{prod_id}-p{p_info['seq']}.jpg"
                dst = settings.UPLOAD_DIR / dst_name
                shutil.copy2(src, dst)
                url = f"/uploads/{dst_name}"
                poster_urls.append(url)

                pid = f"ps-flow-{prod_id}-{p_info['seq']}"
                row = PosterAsset(
                    id=pid,
                    batch_id=batch_id,
                    product_id=prod_id,
                    storyboard_id="",
                    seq=int(p_info["seq"]),
                    role=str(p_info["role"]),
                    camera="特写" if int(p_info["seq"]) == 3 else "中景",
                    title=str(p_info["title"]),
                    prompt=f"Google Flow Nano Banana 3 商业宣传海报 · {p_info['title']}",
                    image_url=url,
                    ratio="3:4",
                    provider="google_flow",
                    model=str(p_info.get("model") or "google-flow/nano-banana-3"),
                )
                db.add(row)
                imported_posters += 1

                # 同步到微信小程序商品详情轮播 + 旗舰主视觉同步至首页爆款种草
                placements = ["home_feed", "product_gallery"] if int(p_info["seq"]) == 1 else ["product_gallery"]
                for pl in placements:
                    sc = MiniProgramShowcase(
                        id=f"sc-{uuid.uuid4().hex[:10]}",
                        media_type="poster",
                        source_id=pid,
                        product_id=prod_id,
                        product_title=product.title[:255],
                        title=str(p_info["title"])[:128],
                        media_url=url,
                        cover_url=url,
                        placement=pl,
                        sort_order=sort_base - int(p_info["seq"]),
                        status="已上架",
                    )
                    db.add(sc)
                    imported_showcases += 1

            # 若第 1 张旗舰海报就绪，顺带让商品也有干净高清封面可选（保留原 product.image 或使用 poster_1）
            hero_cover = poster_urls[0] if poster_urls else (product.image or "")

            # 导入 Flow 真人中文口播宣传视频 + 分镜项目
            v_info = item.get("video") or {}
            v_src = FLOW_ROOT / v_info.get("file", "")
            if v_info and v_src.exists():
                v_name = f"flow-video-{prod_id}.mp4"
                v_dst = settings.MEDIA_DIR / v_name
                shutil.copy2(v_src, v_dst)
                v_url = f"/media/{v_name}"

                sb_id = f"sb-flow-{prod_id}"
                sb = Storyboard(
                    id=sb_id,
                    product_id=prod_id,
                    product_title=product.title,
                    cover=hero_cover,
                    ratio="9:16",
                    voice="Google Flow 原生中文口播",
                    facts=json.dumps(
                        [
                            {"id": "f1", "text": f"售价 {product.price:g} 元"},
                            {"id": "f2", "text": f"当前库存 {product.stock} 件"},
                            {"id": "f3", "text": f"来源平台 {product.platform}"},
                        ],
                        ensure_ascii=False,
                    ),
                    notices="[]",
                    status="已完成",
                )
                db.add(sb)

                shot = StoryboardShot(
                    id=f"sh-flow-{prod_id}-1",
                    storyboard_id=sb_id,
                    seq=1,
                    start=0.0,
                    duration=float(v_info.get("duration") or 8),
                    visual=str(v_info.get("script") or ""),
                    image=hero_cover,
                    narration="",
                    caption="",
                    camera="中景",
                    transition="无",
                    shot_type="ai",
                    params=json.dumps(
                        {
                            "aiVideo": v_url,
                            "aiProvider": "google_flow",
                            "aiModel": str(v_info.get("model") or "google-flow/veo-omni-1.2"),
                        },
                        ensure_ascii=False,
                    ),
                )
                db.add(shot)

                vt_id = f"vt-flow-{prod_id}"
                vt = VideoTask(
                    id=vt_id,
                    storyboard_id=sb_id,
                    product_title=product.title,
                    cover=hero_cover,
                    status="已完成",
                    progress=100,
                    duration=int(v_info.get("duration") or 8),
                    output_path=v_name,
                    render_mode="ai",
                    note="Google Flow（Omni 1.2 / Veo 3.1）真人原生中文口播成片",
                    error_msg="",
                    created_at=datetime.now(),
                )
                db.add(vt)
                imported_videos += 1

                # 同步到微信小程序首页爆款种草 + 商品详情页爆款视频 Tab
                for pl in ("home_feed", "product_video"):
                    sc_v = MiniProgramShowcase(
                        id=f"sc-{uuid.uuid4().hex[:10]}",
                        media_type="video",
                        source_id=vt_id,
                        product_id=prod_id,
                        product_title=product.title[:255],
                        title=str(v_info.get("title") or f"{product.title[:18]} · 口播宣传片")[:128],
                        media_url=v_url,
                        cover_url=hero_cover,
                        placement=pl,
                        sort_order=sort_base + 50,
                        status="已上架",
                    )
                    db.add(sc_v)
                    imported_showcases += 1

            sort_base -= 20

        db.commit()
        print(
            f"[DONE] Imported Flow assets -> posters={imported_posters}, "
            f"videos={imported_videos}, miniprogram_showcases={imported_showcases}",
            flush=True,
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
