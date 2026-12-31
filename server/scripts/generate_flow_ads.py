"""使用 Google Flow (gflow CLI: Nano Banana 3 / 2.1 + Omni 1.2) 为精选商品批量生成商业海报（每品 3 张 3:4）与真人中文口播宣传视频（每品 1 条 9:16 8s）。

支持断点续跑（已存在且大于最小字节的文件自动跳过），严格串行调用以遵守 Chromium profile 独占锁约束。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from PIL import Image

BASE_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = BASE_DIR / "data" / "uploads"
OUT_ROOT = BASE_DIR / "data" / "flow_ads"
_GEMINI_AD_ENV = os.getenv("GEMINI_AD_DIR", "").strip()
GEMINI_AD_DIR = Path(_GEMINI_AD_ENV) if _GEMINI_AD_ENV else None

PROFILE = os.getenv("GFLOW_PROFILE", "").strip()
PROJECT_ID = os.getenv("GFLOW_PROJECT_ID", "").strip()


def _prepare_clean_refs() -> dict[str, Path]:
    refs_dir = OUT_ROOT / "_refs"
    refs_dir.mkdir(parents=True, exist_ok=True)

    # p-002: 若设置了 GEMINI_AD_DIR 且存在参考图则优先复用，否则回退上传目录原图
    p002_ref = (GEMINI_AD_DIR / "保温杯.jpeg") if GEMINI_AD_DIR else UPLOAD_DIR / "3fcca9f4aef944c0.jpg"
    if not p002_ref.exists():
        p002_ref = UPLOAD_DIR / "3fcca9f4aef944c0.jpg"

    # p-387dc56bad: 原图已经是纯净白底无字午睡枕
    p_pillow_ref = UPLOAD_DIR / "bafb137bd0794c40.jpg"

    # p-006: 裁掉左侧 1688 促销字，只保留右侧干净的浅灰+黑色底拼接双肩包
    p006_src = UPLOAD_DIR / "5f8395b6e55044e9.jpg"
    p006_clean = refs_dir / "p-006_backpack_clean.jpg"
    if p006_src.exists() and not p006_clean.exists():
        im = Image.open(p006_src).convert("RGB")
        w, h = im.size
        crop = im.crop((int(w * 0.31), int(h * 0.02), w, int(h * 0.99)))
        crop.save(p006_clean, quality=95)

    return {
        "p-002": p002_ref,
        "p-387dc56bad": p_pillow_ref,
        "p-006": p006_clean if p006_clean.exists() else p006_src,
    }


def _copy_existing_p002_assets() -> None:
    if not GEMINI_AD_DIR or not GEMINI_AD_DIR.exists():
        return
    target = OUT_ROOT / "p-002"
    target.mkdir(parents=True, exist_ok=True)
    mapping = [
        (GEMINI_AD_DIR / "保温杯.jpeg", target / "poster_1.jpg"),
        (GEMINI_AD_DIR / "保温杯2.jpeg", target / "poster_2.jpg"),
        (GEMINI_AD_DIR / "gemini_generated_video_4f19f349.mp4", target / "video_1.mp4"),
    ]
    for src, dst in mapping:
        if src.exists() and (not dst.exists() or dst.stat().st_size < 10_000):
            shutil.copy2(src, dst)
            print(f"[REUSE] Copied {src.name} -> {dst}", flush=True)


def _run_cmd(cmd: list[str], timeout: int = 420) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["GFLOW_CLI_UPDATE_CHECK"] = "0"
    env["PYTHONUTF8"] = "1"
    print(f"[RUN] {' '.join(cmd[:6])} ... (out={cmd[-1]})", flush=True)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _newest_file(folder: Path, exts: tuple[str, ...], before: set[Path]) -> Path | None:
    cands = [
        p for p in folder.rglob("*")
        if p.is_file() and p.suffix.lower() in exts and p not in before and p.stat().st_size > 10_000
    ]
    if not cands:
        return None
    cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0]


def generate_poster(
    product_id: str,
    slot: int,
    ref_path: Path,
    prompt: str,
    model: str = "nano3",
    aspect: str = "3:4",
) -> Path:
    prod_dir = OUT_ROOT / product_id
    prod_dir.mkdir(parents=True, exist_ok=True)
    final_path = prod_dir / f"poster_{slot}.jpg"
    if final_path.exists() and final_path.stat().st_size > 40_000:
        print(f"[SKIP] {final_path} already exists ({final_path.stat().st_size} bytes)", flush=True)
        return final_path

    tmp_dir = prod_dir / f"_tmp_p{slot}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    before = set(tmp_dir.rglob("*"))

    models_to_try = [model, "nano2"] if model != "nano2" else ["nano2"]
    last_err = ""
    for m in models_to_try:
        cmd = [
            "gflow", "image", "i2i", prompt,
            "--ref", str(ref_path),
            "--model", m,
            "--aspect", aspect,
            "-n", "1",
            "--out", str(tmp_dir),
            "--json",
        ]
        if PROJECT_ID:
            cmd.extend(["--project", PROJECT_ID])
        if PROFILE:
            cmd.extend(["--profile", PROFILE])
        rc, out, err = _run_cmd(cmd, timeout=300)
        new_file = _newest_file(tmp_dir, (".png", ".jpg", ".jpeg", ".webp"), before)
        if rc == 0 and new_file:
            im = Image.open(new_file).convert("RGB")
            im.save(final_path, format="JPEG", quality=93)
            print(f"[OK] Generated {product_id} poster_{slot} via {m} -> {final_path} ({im.size})", flush=True)
            return final_path
        last_err = f"rc={rc} stdout={out[-400:]} stderr={err[-400:]}"
        print(f"[WARN] {product_id} poster_{slot} failed with {m}: {last_err}", flush=True)

    raise RuntimeError(f"Failed to generate poster {product_id} #{slot}: {last_err}")


def generate_host_frame(
    product_id: str,
    ref_path: Path,
    frame_prompt: str,
) -> Path:
    """用 Nano Banana 先生成 9:16 真人主播+商品同框首帧（零视频积分，100% 锁死商品外观）。"""
    prod_dir = OUT_ROOT / product_id
    prod_dir.mkdir(parents=True, exist_ok=True)
    frame_path = prod_dir / "host_frame.jpg"
    if frame_path.exists() and frame_path.stat().st_size > 40_000:
        print(f"[SKIP] {frame_path} already exists ({frame_path.stat().st_size} bytes)", flush=True)
        return frame_path

    tmp_dir = prod_dir / "_tmp_host"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    before = set(tmp_dir.rglob("*"))

    last_err = ""
    for m in ("nano2", "nano3"):
        cmd = [
            "gflow", "image", "i2i", frame_prompt,
            "--ref", str(ref_path),
            "--model", m,
            "--aspect", "9:16",
            "-n", "1",
            "--out", str(tmp_dir),
            "--json",
        ]
        if PROJECT_ID:
            cmd.extend(["--project", PROJECT_ID])
        if PROFILE:
            cmd.extend(["--profile", PROFILE])
        rc, out, err = _run_cmd(cmd, timeout=300)
        new_file = _newest_file(tmp_dir, (".png", ".jpg", ".jpeg", ".webp"), before)
        if rc == 0 and new_file:
            im = Image.open(new_file).convert("RGB")
            im.save(frame_path, format="JPEG", quality=93)
            print(f"[OK] Generated {product_id} host_frame via {m} -> {frame_path} ({im.size})", flush=True)
            return frame_path
        last_err = f"rc={rc} stdout={out[-400:]} stderr={err[-400:]}"
        print(f"[WARN] {product_id} host_frame failed with {m}: {last_err}", flush=True)

    raise RuntimeError(f"Failed to generate host_frame {product_id}: {last_err}")


def generate_video(
    product_id: str,
    ref_path: Path,
    frame_prompt: str,
    video_prompt: str,
    model: str = "veo-lite",
    duration: int = 8,
    aspect: str = "9:16",
) -> Path:
    prod_dir = OUT_ROOT / product_id
    prod_dir.mkdir(parents=True, exist_ok=True)
    final_path = prod_dir / "video_1.mp4"
    if final_path.exists() and final_path.stat().st_size > 200_000:
        print(f"[SKIP] {final_path} already exists ({final_path.stat().st_size} bytes)", flush=True)
        return final_path

    # Step 1: 锁定 9:16 主播+商品首帧
    host_frame = generate_host_frame(product_id, ref_path, frame_prompt)

    tmp_dir = prod_dir / "_tmp_v1"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    before = set(tmp_dir.rglob("*"))

    last_err = ""
    for m in (model, "omni-1.2"):
        cmd = [
            "gflow", "video", "i2v",
            "--initial-frame", str(host_frame),
            video_prompt,
            "--model", m,
            "--aspect", aspect,
            "--duration", str(duration),
            "--max-credits", "60",
            "--out-dir", str(tmp_dir),
            "--json",
        ]
        if PROJECT_ID:
            cmd.extend(["--project", PROJECT_ID])
        if PROFILE:
            cmd.extend(["--profile", PROFILE])
        rc, out, err = _run_cmd(cmd, timeout=480)
        new_file = _newest_file(tmp_dir, (".mp4", ".webm", ".mov"), before)
        if rc == 0 and new_file:
            shutil.copy2(new_file, final_path)
            print(f"[OK] Generated {product_id} video_1 via {m} -> {final_path} ({final_path.stat().st_size} bytes)", flush=True)
            return final_path
        last_err = f"rc={rc} stdout={out[-400:]} stderr={err[-400:]}"
        print(f"[WARN] {product_id} video_1 failed with {m}: {last_err}", flush=True)

    raise RuntimeError(f"Failed to generate video {product_id}: {last_err}")


POSTER_PLANS: list[dict] = [
    # --- p-002 保温杯：已有 2 张精品海报 + 1 条口播视频，只需补第 3 张工艺细节/冷热双效海报 ---
    {
        "product_id": "p-002",
        "slot": 3,
        "role": "工艺材质细节海报",
        "title": "316L医用级内胆 · 24H冷热双锁温",
        "prompt": (
            "Premium high-end Chinese e-commerce commercial photography poster, 3:4 vertical portrait. "
            "Keep the exact cream-white and matte-black 500ml stainless steel insulated thermos bottles from the reference image, "
            "standing side by side on a cool brushed dark slate stone surface with crystal clear ice cubes and gentle warm steam wisps framing the contrast of cold and hot insulation. "
            "Soft dramatic studio rim lighting highlighting the smooth matte powder coating and gleaming 316L stainless steel inner rim of the open bottle. "
            "Clean luxury editorial Chinese typography at the top: large crisp white sans-serif headline '冷热双效 24H锁温', subtitle '316L食品级内胆 · 咖啡茶饮不串味'. "
            "At the bottom, three sleek semi-transparent frosted glass pill badges in crisp Chinese text: '316L镜面内胆', '轻盈便携提绳', '全天候保温保冷'. "
            "Ultra-sharp commercial studio lighting, minimalist luxury composition, zero typos, no extra watermarks."
        ),
    },
    # --- p-387dc56bad 办公室午睡枕：3 张完整旗舰海报 ---
    {
        "product_id": "p-387dc56bad",
        "slot": 1,
        "role": "旗舰主视觉海报",
        "title": "人体工学午睡枕 · 午休深睡不压手",
        "prompt": (
            "Premium high-end Chinese e-commerce flagship commercial poster, 3:4 vertical portrait. "
            "Keep the exact pale sky-blue and cool light-grey arched hollow ergonomic office nap pillow from the reference image, "
            "displayed majestically on a sculptural minimalist matte slate-blue stone plinth in a clean luxury studio with soft cool-warm directional key lighting and subtle soft shadows. "
            "Clean Apple-and-Atour style Chinese typography in the spacious upper area: bold crisp dark charcoal headline '人体工学午睡枕', "
            "refined subtitle '中空环抱释压 · 午休十五分钟满电复活'. "
            "At the bottom, three sleek frosted glass pill badges with crisp Chinese text: '中空不压手臂', '慢回弹记忆棉', '透气亲肤面料'. "
            "Ultra-clean commercial product photography, accurate 3D pillow proportions, zero clutter, zero typos."
        ),
    },
    {
        "product_id": "p-387dc56bad",
        "slot": 2,
        "role": "工位场景种草海报",
        "title": "把深睡搬进工位 · 趴睡不麻手不压脸",
        "prompt": (
            "Warm sunlit editorial lifestyle Chinese e-commerce poster, 3:4 vertical portrait. "
            "Keep the exact pale sky-blue and light-grey arched hollow ergonomic office nap pillow from the reference image, "
            "placed naturally on a warm oak wood office desk beside a closed silver laptop, a ceramic mug, and lush indoor greenery bathed in soft golden afternoon window sunlight with gentle leaf shadows on the cream wall. "
            "Clean elegant dark serif Chinese typography in the bright airy top space: large headline '把深睡搬进工位', "
            "subtitle '抬头护颈 · 趴睡透气不憋闷'. "
            "At the bottom margin, subtle crisp Chinese caption '贴合人脸弧度 · 办公室与课桌午休必备'. "
            "MUJI and Atour Planet editorial photography aesthetic, authentic warm sunlight, sharp focus on the pillow."
        ),
    },
    {
        "product_id": "p-387dc56bad",
        "slot": 3,
        "role": "材质结构细节海报",
        "title": "高密度慢回弹 · 科学护颈曲度",
        "prompt": (
            "Ultra-clean minimalist macro craftsmanship Chinese e-commerce poster, 3:4 vertical portrait. "
            "Keep the exact pale sky-blue and light-grey arched hollow ergonomic office nap pillow from the reference image, "
            "shot at a slightly elevated three-quarter studio angle on a soft warm-white travertine surface, showcasing the smooth breathable knit fabric texture, curved neck support cradle, and generous hollow arm-tunnel underneath with soft volumetric side light. "
            "Clean editorial Chinese typography at the top: bold refined headline '科学护颈 慢回弹支撑', "
            "subtitle '零压记忆绵芯 · 久枕不塌陷'. "
            "At the bottom, three clean frosted glass pill badges in crisp Chinese text: '3秒慢回弹', '双侧呼吸透气', '可拆洗枕套'. "
            "High-resolution studio macro clarity, harmonious cool-blue and ivory palette, zero typos."
        ),
    },
    # --- p-006 大容量双肩通勤包：3 张完整旗舰海报 ---
    {
        "product_id": "p-006",
        "slot": 1,
        "role": "旗舰主视觉海报",
        "title": "都市防泼水双肩包 · 轻盈大容量通勤",
        "prompt": (
            "Luxury architectural dark studio Chinese e-commerce flagship poster, 3:4 vertical portrait. "
            "Keep the exact sleek heather-grey minimalist rectangular commuter backpack with diagonal front pocket seam, vertical front zipper, and matte black lower panel from the reference image, "
            "standing upright on a dark monolithic textured charcoal stone pedestal with refined rim lighting and moody atmospheric studio depth. "
            "Clean bold white sans-serif Chinese typography in the upper dark space: headline '都市防泼水双肩包', "
            "subtitle '轻盈减负结构 · 15.6寸电脑独立护舱'. "
            "At the bottom, three sleek dark frosted glass pill badges with crisp white Chinese text: '高密防泼水面料', '多仓有序收纳', '立体护脊背负'. "
            "Zero extra logos or 1688 text, ultra-sharp commercial product photography, zero typos."
        ),
    },
    {
        "product_id": "p-006",
        "slot": 2,
        "role": "商务通勤场景海报",
        "title": "装下你的城市日常 · 通勤出差一步到位",
        "prompt": (
            "Warm minimalist urban lifestyle Chinese e-commerce poster, 3:4 vertical portrait. "
            "Keep the exact sleek heather-grey minimalist commuter backpack with matte black lower panel from the reference image, "
            "resting neatly on a sunlit warm oak café or modern studio desk beside a sleek aluminum laptop, leather notebook, and espresso cup, with warm morning sunlight streaming through floor-to-ceiling windows. "
            "Refined dark charcoal Chinese editorial typography at the top: headline '装下你的城市日常', "
            "subtitle '干练极简轮廓 · 商务通勤与短途出差皆宜'. "
            "At the bottom margin, subtle crisp Chinese caption '大容量分层设计 · 告别凌乱与负重感'. "
            "Premium Scandinavian-Japanese lifestyle photography look, natural soft shadows, sharp backpack detail."
        ),
    },
    {
        "product_id": "p-006",
        "slot": 3,
        "role": "防泼水面料特写海报",
        "title": "莲叶级防泼水 · 雨天通勤从容无忧",
        "prompt": (
            "High-impact commercial studio craftsmanship poster, 3:4 vertical portrait. "
            "Keep the exact sleek heather-grey minimalist commuter backpack with diagonal seam and matte black base from the reference image, "
            "photographed in a crisp close-up hero composition with sparkling clear water droplets beading naturally on the tightly woven grey water-repellent fabric surface, dramatic cool studio lighting against a clean deep slate-grey backdrop. "
            "Clean crisp white Chinese typography at the top: headline '莲叶级防泼水面料', "
            "subtitle '水珠一抖即落 · 耐磨抗撕裂守护电子设备'. "
            "At the bottom, three clean translucent glass badges in crisp Chinese text: '防泼抗污', '顺滑防水拉链', '轻量化耐磨'. "
            "Crisp macro texture of fabric and water beads, ultra-clean layout, zero typos."
        ),
    },
]


VIDEO_PLANS: list[dict] = [
    {
        "product_id": "p-387dc56bad",
        "title": "办公室午睡枕 · 真人实测口播宣传片",
        "frame_prompt": (
            "Full-frame vertical 9:16 realistic lifestyle portrait photography, no text, no captions, no borders. "
            "An ordinary friendly East Asian office worker woman with a natural everyday look, shoulder-length black hair, wearing a soft cream knit sweater, "
            "sitting comfortably at a sunlit warm wooden desk in a bright minimalist studio room with soft window light and blurred green plants behind her. "
            "Resting right in front of her on the wooden desk is the exact pale sky-blue and cool light-grey arched hollow ergonomic office nap pillow from the reference image, clearly visible at natural real-world scale. "
            "She smiles warmly toward the camera with her hands resting naturally beside the pillow, clean authentic lighting, natural skin texture."
        ),
        "video_prompt": (
            "Full-frame vertical 9:16 live-action video filling the entire frame edge to edge, no letterbox bars, no borders, no subtitles, no on-screen text. "
            "Fixed steady medium close-up camera, completely still background. "
            "The presenter smiling warmly at the wooden desk picks up the pale sky-blue and light-grey arched ergonomic nap pillow from the desk, "
            "gently presses the plush slow-rebound memory foam with one hand to demonstrate its soft resilience, and tilts it slightly to show the hollow arm-rest cutout underneath, keeping the pillow shape and colorway completely consistent. "
            "She speaks warmly and clearly in natural Mandarin Chinese with synchronized lip movement, relaxed friendly pace, quiet indoor acoustics: "
            "\"午休趴睡总手麻？这款中空护颈午睡枕，慢回弹记忆棉不压脸，手臂轻松穿过，午休一刻钟精神一下午！\""
        ),
    },
    {
        "product_id": "p-006",
        "title": "大容量防泼水通勤包 · 真人实测口播宣传片",
        "frame_prompt": (
            "Full-frame vertical 9:16 realistic lifestyle portrait photography, no text, no captions, no borders. "
            "An ordinary friendly East Asian lifestyle presenter woman with a natural everyday appearance, neat dark hair, wearing a relaxed ivory cotton shirt, "
            "sitting comfortably behind a sunlit warm oak desk in a bright modern minimalist workspace with soft daylight and blurred greenery in the background. "
            "Standing upright on the wooden desk right beside her is the exact sleek heather-grey minimalist rectangular commuter backpack with diagonal front pocket seam, vertical front zipper, and matte black lower panel from the reference image. "
            "She smiles naturally at the camera with one hand resting lightly near the backpack, authentic natural daylight, sharp focus."
        ),
        "video_prompt": (
            "Full-frame vertical 9:16 live-action video filling the entire frame edge to edge, no letterbox bars, no borders, no subtitles, no on-screen text. "
            "Fixed steady medium close-up camera, completely still sunlit workspace background. "
            "The presenter turns slightly toward the sleek heather-grey and black commuter backpack on the wooden desk, "
            "gently brushes her hand across the structured water-repellent grey fabric, then smoothly pulls the vertical front zipper slightly and lifts the backpack by its top handle to show its lightweight slim profile, keeping the exact backpack design consistent throughout. "
            "She speaks clearly and naturally in Mandarin Chinese with synchronized lip movement, relaxed conversational pace, quiet room audio: "
            "\"通勤出差一个包就够！高密防泼水面料耐磨抗造，独立电脑舱多层收纳，装满也不显臃肿，背一天都轻盈！\""
        ),
    },
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="all", help="all | posters | videos | trial")
    parser.add_argument("--product", default="", help="filter by product_id")
    args = parser.parse_args()

    refs = _prepare_clean_refs()
    _copy_existing_p002_assets()

    if args.only == "trial":
        plan = POSTER_PLANS[0]
        generate_poster(plan["product_id"], plan["slot"], refs[plan["product_id"]], plan["prompt"])
        return

    if args.only in ("all", "posters"):
        for plan in POSTER_PLANS:
            if args.product and plan["product_id"] != args.product:
                continue
            generate_poster(plan["product_id"], plan["slot"], refs[plan["product_id"]], plan["prompt"])

    if args.only in ("all", "videos"):
        for vplan in VIDEO_PLANS:
            if args.product and vplan["product_id"] != args.product:
                continue
            generate_video(
                vplan["product_id"],
                refs[vplan["product_id"]],
                vplan["frame_prompt"],
                vplan["video_prompt"],
            )

    manifest_path = OUT_ROOT / "manifest.json"
    manifest = {
        "project_id": PROJECT_ID,
        "profile": PROFILE,
        "products": {
            "p-002": {
                "title": "316 不锈钢保温杯 500ml",
                "posters": [
                    {"seq": 1, "role": "旗舰主视觉海报", "title": "316L不锈钢保温杯 · 24H长效锁温", "file": "p-002/poster_1.jpg", "model": "google-flow/nano-banana-3"},
                    {"seq": 2, "role": "桌面场景种草海报", "title": "把温暖装进口袋 · 杯盖秒变小杯", "file": "p-002/poster_2.jpg", "model": "google-flow/nano-banana-3"},
                    {"seq": 3, "role": "工艺材质细节海报", "title": "316L医用级内胆 · 24H冷热双锁温", "file": "p-002/poster_3.jpg", "model": "google-flow/nano-banana-3"},
                ],
                "video": {
                    "title": "316不锈钢保温杯 · 真人实测口播宣传片",
                    "file": "p-002/video_1.mp4",
                    "duration": 8,
                    "model": "google-flow/veo-omni-1.2",
                    "script": "真人实景口播（9:16 竖屏 · 8秒原生中文配音）：主播在阳光木桌前手拿米白与曜石黑两款 500mL 保温杯，拧开杯盖展示 316L 不锈钢内胆与杯盖小杯设计，自然口播介绍装咖啡泡茶不串味、24小时长效锁温、通勤出游闭眼入。",
                },
            },
            "p-387dc56bad": {
                "title": "办公室午睡枕工位睡枕小学生午休睡觉枕头抱枕办公室午睡枕款",
                "posters": [
                    {"seq": 1, "role": "旗舰主视觉海报", "title": "人体工学午睡枕 · 午休深睡不压手", "file": "p-387dc56bad/poster_1.jpg", "model": "google-flow/nano-banana-3"},
                    {"seq": 2, "role": "工位场景种草海报", "title": "把深睡搬进工位 · 趴睡不麻手不压脸", "file": "p-387dc56bad/poster_2.jpg", "model": "google-flow/nano-banana-3"},
                    {"seq": 3, "role": "材质结构细节海报", "title": "高密度慢回弹 · 科学护颈曲度", "file": "p-387dc56bad/poster_3.jpg", "model": "google-flow/nano-banana-3"},
                ],
                "video": {
                    "title": "办公室午睡枕 · 真人实测口播宣传片",
                    "file": "p-387dc56bad/video_1.mp4",
                    "duration": 8,
                    "model": "google-flow/veo-omni-1.2",
                    "script": "真人实景口播（9:16 竖屏 · 8秒原生中文配音）：主播在明亮工位木桌前手拿蓝灰人体工学中空午睡枕，按压展示高密度慢回弹记忆棉并展示中空透气通道，自然口播：\"上班族午休趴睡总手麻？这款中空护颈午睡枕，慢回弹记忆棉贴合不压脸，手臂轻松穿过不发麻，午休一刻钟精神一下午！\"",
                },
            },
            "p-006": {
                "title": "大容量双肩通勤包 防泼水",
                "posters": [
                    {"seq": 1, "role": "旗舰主视觉海报", "title": "都市防泼水双肩包 · 轻盈大容量通勤", "file": "p-006/poster_1.jpg", "model": "google-flow/nano-banana-3"},
                    {"seq": 2, "role": "商务通勤场景海报", "title": "装下你的城市日常 · 通勤出差一步到位", "file": "p-006/poster_2.jpg", "model": "google-flow/nano-banana-3"},
                    {"seq": 3, "role": "防泼水面料特写海报", "title": "莲叶级防泼水 · 雨天通勤从容无忧", "file": "p-006/poster_3.jpg", "model": "google-flow/nano-banana-3"},
                ],
                "video": {
                    "title": "大容量防泼水通勤包 · 真人实测口播宣传片",
                    "file": "p-006/video_1.mp4",
                    "duration": 8,
                    "model": "google-flow/veo-omni-1.2",
                    "script": "真人实景口播（9:16 竖屏 · 8秒原生中文配音）：主播在阳光工作台前展示浅灰黑底防泼水通勤双肩包，轻抚高密面料并拉开前仓拉链演示挺括分区，自然口播：\"通勤出差一个包就够了！这款双肩包面料防泼水又耐磨，独立电脑舱加上多层收纳，装满也不显臃肿，背一天都轻盈减负！\"",
                },
            },
        },
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Manifest written -> {manifest_path}", flush=True)


if __name__ == "__main__":
    main()
