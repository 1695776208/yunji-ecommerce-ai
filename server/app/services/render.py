"""L1 渲染：真实商品图 + 运镜 + edge-tts 配音 + FFmpeg 合成 9:16 MP4。

链路：整段一次性 TTS → 读实际音频时长 → 按字数权重回写每镜时长 → 逐镜出片段 → 按转场合并。

**分镜字段必须真正参与出片**（早期版本完全忽略 visual/camera/transition，
导致「分镜写得再细，成片还是同一张图缓慢放大」）：
- `camera` 运镜 → 不同的 zoompan 轨迹（特写推近 / 全景拉远 / 中景横移 / 俯拍平移）
- `transition` 转场 → 镜与镜之间用 xfade 真实转场（硬切 / 淡入淡出 / 推入 / 缩放）
- `visual` 画面描述 → `visual_mode=ai` 时作为文生视频提示词逐镜生成真实画面
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import mimetypes
import os
import shutil
import struct
import subprocess
import time
import uuid
import wave
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Storyboard, StoryboardShot, VideoTask

logger = logging.getLogger(__name__)

FONT = "C\\:/Windows/Fonts/msyh.ttc"
RESOLUTIONS = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}

# 运镜 → zoompan 参数。分镜里写的 camera 必须真的改变画面运动，
# 否则 5 个镜头全是同一套「缓慢放大」，等于分镜白写。
#   zoom_from/zoom_to：起止缩放；x/y：平移轨迹（zoompan 表达式，可用 on=当前帧号）
CAMERA_MOVES: dict[str, dict[str, str]] = {
    # 特写：从商品主体推近到细节，焦点落在画面中上部
    "特写": {"z": "1.18+0.42*on/{frames}", "x": "iw/2-(iw/zoom/2)", "y": "ih*0.42-(ih/zoom/2)"},
    # 中景：缓推 + 轻微横向漂移，避免死板
    "中景": {"z": "1.08+0.16*on/{frames}", "x": "iw/2-(iw/zoom/2)+iw*0.04*on/{frames}", "y": "ih/2-(ih/zoom/2)"},
    # 全景：反向拉远，先给细节再露出整体
    "全景": {"z": "1.42-0.34*on/{frames}", "x": "iw/2-(iw/zoom/2)", "y": "ih/2-(ih/zoom/2)"},
    # 俯拍：固定缩放，从上往下平移扫过
    "俯拍": {"z": "1.22", "x": "iw/2-(iw/zoom/2)", "y": "ih*0.12+ih*0.30*on/{frames}"},
}
DEFAULT_CAMERA = "中景"

# 模型写的运镜词不一定是这四个规范值（「近景」「远景」「俯视」很常见）。
# 不做归一化就会静默落到中景——分镜写「近景特写」成片却是中景，等于白写。
CAMERA_ALIASES: dict[str, str] = {
    "特写": "特写", "近景": "特写", "微距": "特写", "细节": "特写", "推近": "特写",
    "中景": "中景", "平拍": "中景", "跟拍": "中景", "横移": "中景", "摇镜": "中景",
    "全景": "全景", "远景": "全景", "大全景": "全景", "拉远": "全景", "广角": "全景",
    "俯拍": "俯拍", "俯视": "俯拍", "鸟瞰": "俯拍", "顶拍": "俯拍",
}


def _normalize_camera(camera: str) -> str:
    """把任意运镜描述归一到 CAMERA_MOVES 的四个规范键。"""
    key = (camera or "").strip()
    if key in CAMERA_MOVES:
        return key
    if key in CAMERA_ALIASES:
        return CAMERA_ALIASES[key]
    # 复合描述（「缓慢俯拍特写」）：景别词优先于机位词——
    # zoompan 首先表达的是景别变化，角度只做补充。
    for alias, standard in CAMERA_ALIASES.items():
        if alias in key:
            return standard
    return DEFAULT_CAMERA

# 转场 → xfade transition 名。分镜里写的 transition 必须真的出现在镜与镜之间。
TRANSITIONS: dict[str, str] = {
    "淡入淡出": "fade",
    "推入": "slideleft",
    "缩放": "zoomin",
    # 硬切 / 无 / 其它未识别值：不走 xfade，直接拼接
}
TRANSITION_SECONDS = 0.4


def ffmpeg_bin() -> str:
    return settings.FFMPEG_PATH


# 无控制台环境（Windows 服务 / 计划任务 / CI / 被重定向的后台进程）里，
# ffmpeg 启动时会去读 stdin，拿不到有效句柄就直接 exit 5 且不打印任何信息——
# 表现是「渲染全失败但日志一片空白」。所以命令一律前置 -nostdin，并抑制控制台窗口。
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _ff(args: list[str]) -> list[str]:
    """构造 ffmpeg 命令行（自动加 -nostdin）。"""
    return [ffmpeg_bin(), "-nostdin", *args]


def spawn(cmd: list[str], timeout: int):
    """统一子进程入口：不继承父进程句柄，避免后台运行时被环境搞死。"""
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    )


def check_ffmpeg() -> tuple[bool, str]:
    exe = ffmpeg_bin()
    if not (Path(exe).exists() or shutil.which(exe)):
        return False, f"找不到 ffmpeg：{exe}（改 server/.env 的 FFMPEG_PATH 指向 ffmpeg.exe）"
    try:
        out = spawn([exe, "-nostdin", "-version"], timeout=10)
        if out.returncode == 0:
            return True, out.stdout.splitlines()[0]
        detail = (out.stderr or out.stdout or "").strip()[:200]
        return False, f"ffmpeg 执行失败（exit {out.returncode}）：{detail or '无输出'}"
    except Exception as exc:
        return False, str(exc)


def _run(cmd: list[str], timeout: int = 600) -> None:
    proc = spawn(cmd, timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 失败: {proc.stderr[-600:]}")


def _probe_duration(path: str) -> float:
    probe = (
        "ffprobe"
        if ffmpeg_bin() == "ffmpeg"
        else str(Path(ffmpeg_bin()).with_name("ffprobe.exe"))
    )
    cmd = [
        probe, "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", path,
    ]
    try:
        out = spawn(cmd, timeout=30)
        return round(float(out.stdout.strip()), 2)
    except Exception:
        return 0.0


async def _tts(text: str, voice: str, out_path: str) -> float:
    import edge_tts

    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(out_path)
    return _probe_duration(out_path)


def _tts_with_retry(text: str, voice: str, out_path: str, attempts: int = 3) -> tuple[bool, float]:
    """edge-tts 走公网，DNS 偶发抖动很常见；重试 + 间隔，失败则返回 False 交给静音兜底。"""
    import time

    last_error = ""
    for n in range(attempts):
        try:
            duration = asyncio.run(_tts(text, voice, out_path))
            if _valid_audio(out_path):
                return True, duration
            last_error = "音频无效（0 字节或不可解码）"
        except Exception as exc:
            last_error = str(exc)[:160]
        try:
            os.remove(out_path)
        except OSError:
            pass
        if n < attempts - 1:
            time.sleep(1.5 * (n + 1))
    logger.warning("tts give up after %s attempts: %s", attempts, last_error)
    return False, 0.0


_CN_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
)


def _cn_font(size: int):
    """取一个中文字体。PIL 默认位图字体不含中文字形，汉字会渲染成方块。"""
    from PIL import ImageFont

    for path in _CN_FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:  # noqa: BLE001  字体损坏就换下一个
                continue
    return ImageFont.load_default()


def _placeholder_image(out_path: str, width: int, height: int, text: str) -> None:
    """无可用商品图时的兜底画面：深色渐变 + 居中中文标题。

    这不是「生成画面」，只是占位，页面上会提示去补商品图。
    """
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), (18, 22, 34))
    draw = ImageDraw.Draw(img)
    # 竖直渐变，避免整屏一块纯色
    for y in range(height):
        k = y / max(height - 1, 1)
        draw.line(
            [(0, y), (width, y)],
            fill=(int(18 + 26 * k), int(22 + 30 * k), int(34 + 46 * k)),
        )
    font = _cn_font(max(int(width * 0.075), 20))
    label = (text or "商品图")[:16]
    bbox = draw.textbbox((0, 0), label, font=font)
    draw.text(
        ((width - (bbox[2] - bbox[0])) / 2, height * 0.46),
        label,
        fill=(226, 232, 244),
        font=font,
    )
    hint_font = _cn_font(max(int(width * 0.038), 14))
    hint = "未上传商品图 · 当前为占位画面"
    hb = draw.textbbox((0, 0), hint, font=hint_font)
    draw.text(
        ((width - (hb[2] - hb[0])) / 2, height * 0.55),
        hint,
        fill=(150, 162, 186),
        font=hint_font,
    )
    img.save(out_path, "JPEG", quality=90)


def resolve_image(image: str) -> str | None:
    """把数据库里存的图片引用解析成本地真实路径。

    商品表只存 URL（/uploads/xxx.jpg），渲染必须映射回 UPLOAD_DIR 下的文件；
    早期直接 Path(image).exists() 永远为假，所以每张分镜都退化成占位图。
    """
    if not image:
        return None
    if image.startswith("/uploads/"):
        name = image[len("/uploads/") :].split("?")[0]
        candidate = settings.UPLOAD_DIR / name
    elif image.startswith(("http://", "https://", "data:")):
        return None
    else:
        candidate = Path(image)
    return str(candidate) if candidate.exists() else None


def resolve_media_video(video_ref: str | None) -> str | None:
    """把镜头 params 中保存的 AI 视频引用（/media/xxx.mp4）解析成本地真实路径。"""
    if not video_ref:
        return None
    ref = video_ref.strip()
    if ref.startswith("/media/"):
        name = ref[len("/media/") :].split("?")[0]
        candidate = settings.MEDIA_DIR / name
    else:
        candidate = Path(ref)
    if candidate.exists() and candidate.is_file() and candidate.stat().st_size >= 1024:
        return str(candidate)
    return None


def load_image_bytes(image_path: str | None) -> tuple[bytes | None, str]:
    """读取本地商品图字节与 MIME，供支持参考图的视频模型（Google Gemini / Veo 等）使用。"""
    if not image_path:
        return None, "image/jpeg"
    p = Path(image_path)
    if not p.exists() or not p.is_file():
        return None, "image/jpeg"
    try:
        raw = p.read_bytes()
        if not raw or len(raw) > 10 * 1024 * 1024:
            return None, "image/jpeg"
        mime, _ = mimetypes.guess_type(str(p))
        if not mime or not mime.startswith("image/"):
            mime = "image/jpeg"
        return raw, mime
    except OSError:
        return None, "image/jpeg"


def _synthesize_bgm_wav(style: str, duration: float, out_path: Path) -> Path:
    """零依赖合成柔和免版权电商背景铺底音乐（WAV）。

    - cheerful：明快温暖的 C-G-Am-F 大调分解和弦 + 轻柔律动
    - tech：克制干净的 Am-F-C-G 科技感脉冲垫音
    """
    sample_rate = 22050
    total_sec = max(duration + 1.5, 4.0)
    total_samples = int(sample_rate * total_sec)

    if style == "tech":
        chords = [
            (220.00, 261.63, 329.63),  # Am
            (174.61, 220.00, 261.63),  # F
            (261.63, 329.63, 392.00),  # C
            (196.00, 246.94, 293.66),  # G
        ]
        bpm = 112.0
    else:
        chords = [
            (261.63, 329.63, 392.00),  # C
            (196.00, 246.94, 293.66),  # G
            (220.00, 261.63, 329.63),  # Am
            (174.61, 220.00, 261.63),  # F
        ]
        bpm = 104.0

    beat_sec = 60.0 / bpm
    bar_sec = beat_sec * 4.0
    fade_in = min(0.8, total_sec * 0.15)
    fade_out = min(1.2, total_sec * 0.2)

    frames = bytearray(total_samples * 2)
    two_pi = 2.0 * math.pi
    for i in range(total_samples):
        t = i / sample_rate
        bar_idx = int(t / bar_sec) % len(chords)
        chord = chords[bar_idx]
        beat_pos = (t % beat_sec) / beat_sec

        # 柔和和弦垫音
        pad = (
            math.sin(two_pi * chord[0] * t) * 0.38
            + math.sin(two_pi * chord[1] * t) * 0.30
            + math.sin(two_pi * chord[2] * t) * 0.24
        )
        # 轻盈分解琶音（避免单调长鸣）
        arp_freq = chord[int(t / (beat_sec * 0.5)) % len(chord)] * 2.0
        arp_env = math.exp(-beat_pos * (5.5 if style == "tech" else 4.2))
        arp = math.sin(two_pi * arp_freq * t) * 0.26 * arp_env

        # 轻微低音脉冲
        bass_env = 0.65 + 0.35 * math.sin(two_pi * t / beat_sec)
        bass = math.sin(two_pi * (chord[0] * 0.5) * t) * 0.28 * bass_env

        val = (pad * 0.55 + arp + bass * 0.45) * 0.38
        if t < fade_in:
            val *= t / fade_in
        elif t > total_sec - fade_out:
            val *= max(0.0, (total_sec - t) / fade_out)

        sample = max(-32767, min(32767, int(val * 32767)))
        struct.pack_into("<h", frames, i * 2, sample)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(frames)
    return out_path


def _prepare_bgm_audio(bgm: str, duration: float, work: Path) -> str | None:
    """准备背景音乐文件：优先使用 server/data/bgm/{bgm}.mp3|wav，不存在则合成免版权铺底音轨。"""
    style = (bgm or "").strip().lower()
    if not style or style in {"none", "off", "无"}:
        return None
    for ext in (".mp3", ".wav", ".m4a", ".aac"):
        custom = settings.BGM_DIR / f"{style}{ext}"
        if custom.exists() and custom.stat().st_size >= 1024:
            return str(custom)
    out = work / f"bgm_{style}.wav"
    _synthesize_bgm_wav(style, duration, out)
    return str(out)


def _escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\u2019")
        .replace("%", "\\%")
        .replace("\n", " ")
    )


def _valid_audio(path: str) -> bool:
    """TTS 失败时会留下 0 字节/残缺文件，exists() 会误判，必须校验可解码。"""
    try:
        if not Path(path).exists() or Path(path).stat().st_size < 1024:
            return False
        return _probe_duration(path) > 0.2
    except Exception:
        return False


def _camera_filter(camera: str, frames: int) -> str:
    """按分镜的运镜生成 zoompan 表达式。

    不同运镜必须给出**可区分**的运动轨迹，否则等于没写运镜。
    """
    move = CAMERA_MOVES[_normalize_camera(camera)]
    # 三个表达式里都可能带 {frames}（进度归一化用），必须逐个替换；
    # 只替换 z 会让 x/y 残留占位符，_build_clip 再 .format(w=,h=) 时直接 KeyError。
    z = move["z"].format(frames=frames)
    x = move["x"].format(frames=frames)
    y = move["y"].format(frames=frames)
    return f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={{w}}x{{h}}:fps=30"


def _build_clip(
    image: str,
    caption: str,
    duration: float,
    width: int,
    height: int,
    out_path: str,
    camera: str = DEFAULT_CAMERA,
    source_video: str | None = None,
) -> None:
    """出单镜**纯视频**片段（不含音轨）。

    音轨统一在最后一步用整段配音合成：转场只作用于画面，
    音频若跟着片段走会在重叠区重复播放。

    `source_video` 有值时用 AI 生成的视频做画面源（按分镜画面描述生成），
    否则用商品图 + 运镜。两种情况都会压字幕。
    """
    frames = max(int(duration * 30), 30)
    safe_caption = _escape_drawtext(caption[:40])
    caption_filter = ""
    if safe_caption:
        caption_filter = (
            f",drawtext=fontfile='{FONT}':text='{safe_caption}':fontsize={int(width/22)}"
            f":fontcolor=white:borderw=3:bordercolor=black@0.6"
            f":x=(w-text_w)/2:y=h-{int(height*0.12)}"
        )

    if source_video:
        # AI 生成的片段：裁成目标画幅、末尾定格补足时长（AI 片段可能比本镜短），再压字幕
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps=30,"
            f"tpad=stop_mode=clone:stop_duration={max(duration, 1.0):.2f}"
            f"{caption_filter}"
        )
        cmd = _ff(["-y", "-i", source_video])
    else:
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,"
            + _camera_filter(camera, frames).format(w=width, h=height)
            + caption_filter
        )
        cmd = _ff(["-y", "-loop", "1", "-i", image])

    cmd += ["-vf", vf, "-an"]
    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-t", f"{max(duration, 0.5):.2f}",
        "-r", "30", out_path,
    ]
    _run(cmd)


def _merge_video(
    clips: list[str], durations: list[float], transitions: list[str], out_path: str
) -> None:
    """按分镜的转场合并视频片段（纯视频，不含音轨）。

    - 全部「硬切/无」→ concat 直接拼（不重编码，快）
    - 任一镜有转场 → xfade 链式转场（需重编码）
    """
    if len(clips) == 1:
        shutil.copyfile(clips[0], out_path)
        return

    # 第 1 镜的转场无处可转（它前面没有镜头），所以只看第 2 镜起
    wanted = [TRANSITIONS.get((t or "").strip()) for t in transitions[1:]]
    if not any(wanted):
        _concat(clips, out_path)
        return

    t = TRANSITION_SECONDS
    inputs: list[str] = []
    for clip in clips:
        inputs += ["-i", clip]

    chain = "[0:v]"
    offset = 0.0
    parts: list[str] = []
    for i in range(1, len(clips)):
        name = wanted[i - 1]
        label = f"[x{i}]"
        # 硬切的镜用极短 fade 近似，避免同一张图上混用 concat 与 xfade 两套滤镜
        kind = name or "fade"
        dur = t if name else 0.04
        # offset 是「已合并输出时间轴」上的起点：每做一次转场，总时长就少 dur。
        # 只累加 durations 会让后面的转场越过片段末尾（画面卡住/黑帧、音画错位）。
        offset += durations[i - 1] - dur
        parts.append(
            f"{chain}[{i}:v]xfade=transition={kind}:duration={dur}:offset={offset:.2f}{label}"
        )
        chain = label

    cmd = _ff(
        ["-y"] + inputs + [
            "-filter_complex", ";".join(parts),
            "-map", chain, "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-r", "30", out_path,
        ]
    )
    _run(cmd, timeout=900)


def _mux_audio(
    video: str,
    audio: str | None,
    total: float,
    out_path: str,
    bgm_audio: str | None = None,
) -> float:
    """把整段配音与可选背景音乐合到已合并好的视频轨上，返回成片实际时长。

    转场会吃掉重叠时长（n 镜检查时少 (n-1)*0.4 秒），视频轨往往比配音短。
    若直接按配音总长裁 -t，最后一句会被截断；所以视频不够长时定格最后一帧补足。
    """
    video_dur = _probe_duration(video)
    pad = max(total - video_dur, 0.0) if total and video_dur else 0.0
    target_t = max(total, 0.5)

    has_voice = bool(audio and Path(audio).exists())
    has_bgm = bool(bgm_audio and Path(bgm_audio).exists())

    cmd = _ff(["-y", "-i", video])
    if has_voice:
        cmd += ["-i", audio]  # input 1: 人声
        if has_bgm:
            cmd += ["-stream_loop", "-1", "-i", bgm_audio]  # input 2: BGM 循环铺底
    elif has_bgm:
        cmd += ["-stream_loop", "-1", "-i", bgm_audio]  # input 1: 仅 BGM
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]

    if pad > 0.05:
        cmd += ["-vf", f"tpad=stop_mode=clone:stop_duration={pad:.2f}"]
        vopts = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"]
    else:
        # 不需要补帧时视频轨直通拷贝，省一次重编码
        vopts = ["-c:v", "copy"]

    if has_voice and has_bgm:
        # 人声为主（1.0），BGM 柔和压低至 0.18 + 尾段淡出，不抢口播清晰度
        fade_start = max(target_t - 1.2, 0.0)
        afilter = (
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume=1.0[v_a];"
            f"[2:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"volume=0.18,afade=t=in:st=0:d=0.6,afade=t=out:st={fade_start:.2f}:d=1.2[b_a];"
            f"[v_a][b_a]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
        )
        cmd += ["-filter_complex", afilter, "-map", "0:v", "-map", "[aout]"]
    elif has_bgm:
        fade_start = max(target_t - 1.2, 0.0)
        cmd += [
            "-map", "0:v", "-map", "1:a",
            "-af", f"volume=0.38,afade=t=in:st=0:d=0.6,afade=t=out:st={fade_start:.2f}:d=1.2",
        ]
    else:
        cmd += ["-map", "0:v", "-map", "1:a"]

    cmd += vopts + [
        "-c:a", "aac", "-b:a", "128k",
        "-t", f"{target_t:.2f}", out_path,
    ]
    _run(cmd)
    return _probe_duration(out_path)


def _concat(clips: list[str], out_path: str) -> None:
    list_file = out_path + ".txt"
    with open(list_file, "w", encoding="utf-8") as f:
        for clip in clips:
            f.write(f"file '{clip.replace(chr(92), '/')}'\n")
    _run(_ff(["-y", "-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", out_path]))
    try:
        os.remove(list_file)
    except OSError:
        pass


def _shot_params_dict(shot: StoryboardShot) -> dict[str, Any]:
    try:
        parsed = json.loads(shot.params or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _shot_has_poster(shot: StoryboardShot) -> bool:
    """判断镜头是否已派发专属生成的无文字商业海报底图（适合直接作图生视频首帧）。"""
    params = _shot_params_dict(shot)
    if params.get("posterId"):
        return True
    return (shot.image or "").strip().startswith("/uploads/poster-")


def _ai_shot_prompt(
    visual: str,
    product_title: str,
    camera: str = "",
    with_reference_image: bool = False,
    from_poster: bool = False,
) -> str:
    """把分镜的画面描述与运镜转成视频生成提示词。

    - with_reference_image=True & from_poster=True：基于分镜派发的商业海报图做首帧图生视频，
      强调延续首帧画面与构图，做流畅运镜与微动态（免费 CogVideoX 与 Google 均适用）；
    - with_reference_image=True（Google Gemini / Veo 等强模型传商品图）：强调还原参考图中的真实商品外观；
    - with_reference_image=False（智谱无海报时的兜底）：纯文生干净棚拍画面，避免误把白底主图当海报加字。
    """
    subject = (product_title or "商品").strip()[:50]
    cam = f"，运镜方式：{camera.strip()}" if (camera or "").strip() else ""
    if with_reference_image and from_poster:
        return (
            f"以首帧商业海报画面为起点，保持主体「{subject}」外观、配色、构图与光影连贯一致，单一连贯镜头无切镜。"
            f"动态演绎：{visual.strip()}{cam}，镜头运动平缓丝滑，光影自然流动。"
            "绝不生成任何文字、字幕、标签、logo、水印或边框，无旁白对白。"
        )
    if with_reference_image:
        return (
            f"单一连贯镜头，无画面切镜（single continuous shot, no scene cuts）。"
            f"高质量商业电商短视频实拍画面：{visual.strip()}{cam}。"
            f"主体商品为「{subject}」，请严格保持参考图片中商品的外观、颜色、材质与比例一致。"
            "自然真实的电影级光影与细腻景深，动作流畅连贯。"
            "画面中绝不出现任何文字、字幕、标题、价格标签、认证徽章、logo、水印或边框，无旁白对白（No dialogue）。"
        )
    return (
        f"单一连贯镜头，无画面切镜（single continuous shot, no scene cuts）。"
        f"电商短视频画面：{visual.strip()}{cam}。"
        f"主体是「{subject}」。纯色简洁背景，柔和棚拍光线，画面干净留白。"
        "画面中不出现任何文字、字幕、标题、标签、logo、水印、边框或其他物体，无旁白对白（No dialogue）。"
    )


def _ai_shot_note(
    done_count: int,
    total: int,
    provider: str,
    model: str,
    elapsed: float,
    concurrency: int = 1,
) -> str:
    """给用户看的实时进度说明。"""
    # 并发下完成数可能瞬间越界（协程回收有先后），夹紧后再拼字符串，
    # 免得前端出现「已完成 6/5 镜」这种自相矛盾的进度。
    total_safe = max(total, 1)
    done_safe = max(0, min(done_count, total_safe))
    mode_tag = f"{concurrency}路并发" if concurrency > 1 else "串行"
    return (
        f"[{provider}/{model}] {mode_tag}生成画面中：已完成 {done_safe}/{total_safe} 镜"
        f"（已用 {elapsed:.0f} 秒）"
    )


def _resolve_product_image(db: Session, storyboard: Storyboard) -> str:
    product_image = ""
    if storyboard.product_id:
        from app.models import Product

        product = db.get(Product, storyboard.product_id)
        if product and product.image:
            product_image = product.image
    return product_image or storyboard.cover or ""


def _parse_bool_mode(flag: str | bool | None, default: bool) -> bool:
    if isinstance(flag, bool):
        return flag
    val = str(flag or "auto").strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return default


async def generate_single_shot_video(
    db: Session,
    storyboard: Storyboard,
    shot: StoryboardShot,
    provider: str = "",
    model: str = "",
    use_product_image: str | bool = "auto",
) -> dict[str, Any]:
    """为单个镜头独立生成 AI 视频片段并写入 shot.params 缓存。"""
    from app.services import video_gen

    target_provider = video_gen.resolve_provider(provider or None, model or None)
    target_model = (model or "").strip() or video_gen.default_model(target_provider)
    if not video_gen.is_configured(target_provider):
        raise video_gen.VideoNotConfigured(video_gen.reason_unavailable(target_provider))

    has_poster = _shot_has_poster(shot)
    use_ref = _parse_bool_mode(
        use_product_image,
        has_poster or video_gen.supports_reference_image(target_provider, target_model),
    )

    product_image = _resolve_product_image(db, storyboard)
    img_path = resolve_image(shot.image) or resolve_image(product_image)
    img_bytes, img_mime = load_image_bytes(img_path) if use_ref else (None, "image/jpeg")
    used_poster_i2v = bool(img_bytes and has_poster and resolve_image(shot.image))

    visual_desc = (shot.visual or "").strip() or (shot.caption or "").strip() or (shot.narration or "").strip()
    if not visual_desc and not img_bytes:
        raise video_gen.VideoGenError("当前镜头的画面描述与商品图均为空，请先填写画面描述")

    prompt = _ai_shot_prompt(
        visual_desc,
        storyboard.product_title,
        camera=shot.camera,
        with_reference_image=bool(img_bytes),
        from_poster=used_poster_i2v,
    )
    res = await video_gen.generate(
        prompt,
        image_bytes=img_bytes,
        mime=img_mime,
        model=target_model,
        provider=target_provider,
        aspect_ratio=storyboard.ratio or "9:16",
        duration=float(shot.duration or 5.0),
    )

    video_name = Path(res["path"]).name
    video_url = f"/media/{video_name}"
    params = _shot_params_dict(shot)

    params["aiVideo"] = video_url
    params["aiProvider"] = res.get("provider") or target_provider
    params["aiModel"] = res.get("model") or target_model
    params["useProductImage"] = bool(img_bytes)
    params["usedPosterI2V"] = used_poster_i2v
    shot.params = json.dumps(params, ensure_ascii=False)
    db.commit()
    db.refresh(shot)

    return {
        "shotId": shot.id,
        "seq": shot.seq,
        "taskId": res["taskId"],
        "videoUrl": video_url,
        "provider": params["aiProvider"],
        "model": params["aiModel"],
        "usedReferenceImage": bool(img_bytes),
        "usedPosterI2V": used_poster_i2v,
        "bytes": res["bytes"],
        "params": params,
    }


def render_task(
    db: Session,
    task: VideoTask,
    visual_mode: str = "image",
    video_provider: str = "",
    video_model: str = "",
    use_product_image: str = "auto",
    bgm: str = "none",
    reuse_cached: bool = True,
) -> None:
    """同步渲染入口（在后台任务里调用）。

    `visual_mode`：
    - `image`（默认）：商品图 + 分镜运镜 + 转场 + 配音字幕（+ 可选 BGM）
    - `ai`：按每镜的画面描述调视频模型生成真实画面（支持多引擎、单镜缓存复用与可控并发）
    """
    storyboard = db.get(Storyboard, task.storyboard_id)
    if not storyboard:
        task.status = "失败"
        task.error_msg = "分镜不存在"
        db.commit()
        return

    ok_ffmpeg, info = check_ffmpeg()
    if not ok_ffmpeg:
        task.status = "失败"
        task.error_msg = f"FFmpeg 不可用：{info}"
        db.commit()
        return

    work = settings.MEDIA_DIR / f"job_{task.id}"
    work.mkdir(parents=True, exist_ok=True)
    width, height = RESOLUTIONS.get(storyboard.ratio, RESOLUTIONS["9:16"])
    t0 = time.monotonic()

    try:
        shots = sorted(storyboard.shots, key=lambda s: s.seq)
        if not shots:
            raise RuntimeError("分镜为空")

        clips: list[str] = []
        total = len(shots)

        product_image = _resolve_product_image(db, storyboard)
        note_placeholder = False
        note_ai_failed: list[str] = []
        reused_count = 0

        # 整段一次性配音：只发一次公网请求（逐镜多次请求极易触发 DNS 抖动），
        # 再用实际音频时长按字数比例回写每镜时间轴。
        narrations = [s.narration.strip() for s in shots]
        full_text = "，".join([n for n in narrations if n])
        full_audio = str(work / "full.mp3")
        tts_ok = False
        full_duration = 0.0
        if full_text:
            tts_ok, full_duration = _tts_with_retry(full_text, storyboard.voice, full_audio)

        if tts_ok and full_duration > 0:
            weights = [max(len(n), 1) for n in narrations]
            total_weight = sum(weights) or 1
            durations = [max(full_duration * w / total_weight, 1.0) for w in weights]
            scale = full_duration / sum(durations)
            durations = [round(d * scale, 1) for d in durations]
        else:
            durations = [max(float(s.duration or 3.0), 1.0) for s in shots]

        # 回写真实时长
        for i, shot in enumerate(shots):
            shot.duration = round(durations[i], 1)
            shot.start = round(sum(durations[:i]), 1)
        db.commit()

        # AI 画面阶段：先复用单镜缓存，再对缺失镜头做可控并发生成
        ai_videos: dict[int, str | None] = {i: None for i in range(total)}
        use_ai = visual_mode == "ai"
        used_provider_label = ""
        poster_i2v_count = 0
        poster_shot_count = sum(1 for s in shots if _shot_has_poster(s))

        if use_ai:
            from app.services import video_gen

            target_provider = video_gen.resolve_provider(video_provider or None, video_model or None)
            target_model = (video_model or "").strip() or video_gen.default_model(target_provider)
            used_provider_label = f"{target_provider}/{target_model}"
            concurrency = video_gen.recommended_concurrency(target_provider, target_model)
            provider_default_ref = video_gen.supports_reference_image(target_provider, target_model)

            # 1) 检查单镜已有 AI 视频缓存
            pending_indices: list[int] = []
            for i, shot in enumerate(shots):
                cached_path = None
                if reuse_cached:
                    p_obj = _shot_params_dict(shot)
                    cached_path = resolve_media_video(p_obj.get("aiVideo"))
                if cached_path:
                    ai_videos[i] = cached_path
                    reused_count += 1
                elif (shot.visual or "").strip() or _shot_has_poster(shot):
                    pending_indices.append(i)

            # 只有确实还有待生成的镜头时才强制校验配置（全部命中缓存时可离线合成）
            if pending_indices and not video_gen.is_configured(target_provider):
                raise RuntimeError(
                    "AI 画面模式需要视频模型：" + video_gen.reason_unavailable(target_provider)
                )

            if pending_indices:
                done_ai = reused_count
                task.progress = int(done_ai / total * 70)
                task.note = _ai_shot_note(
                    done_ai, total, target_provider, target_model, time.monotonic() - t0, concurrency
                )
                db.commit()

                async def _run_batch() -> dict[int, tuple[dict[str, Any] | None, str | None, bool]]:
                    sem = asyncio.Semaphore(concurrency)
                    out: dict[int, tuple[dict[str, Any] | None, str | None, bool]] = {}

                    async def _one(idx: int) -> None:
                        nonlocal done_ai
                        shot = shots[idx]
                        has_poster = _shot_has_poster(shot)
                        shot_use_ref = _parse_bool_mode(
                            use_product_image,
                            has_poster or provider_default_ref,
                        )
                        img_path = resolve_image(shot.image) or resolve_image(product_image)
                        img_bytes, img_mime = (
                            load_image_bytes(img_path) if shot_use_ref else (None, "image/jpeg")
                        )
                        used_poster_i2v = bool(img_bytes and has_poster and resolve_image(shot.image))
                        visual_desc = (
                            (shot.visual or "").strip()
                            or (shot.caption or "").strip()
                            or (shot.narration or "").strip()
                            or storyboard.product_title
                        )
                        prompt = _ai_shot_prompt(
                            visual_desc,
                            storyboard.product_title,
                            camera=shot.camera,
                            with_reference_image=bool(img_bytes),
                            from_poster=used_poster_i2v,
                        )
                        async with sem:
                            try:
                                res = await video_gen.generate(
                                    prompt,
                                    image_bytes=img_bytes,
                                    mime=img_mime,
                                    model=target_model,
                                    provider=target_provider,
                                    aspect_ratio=storyboard.ratio or "9:16",
                                    duration=durations[idx],
                                )
                                out[idx] = (res, None, used_poster_i2v)
                            except Exception as exc:  # noqa: BLE001  单镜失败不拖垮整片
                                logger.warning("AI 画面生成失败（镜 %s）：%s", shot.seq, exc)
                                out[idx] = (None, str(exc), used_poster_i2v)
                            finally:
                                done_ai += 1
                                task.progress = int(done_ai / total * 70)
                                task.note = _ai_shot_note(
                                    done_ai,
                                    total,
                                    target_provider,
                                    target_model,
                                    time.monotonic() - t0,
                                    concurrency,
                                )
                                db.commit()

                    await asyncio.gather(*(_one(idx) for idx in pending_indices))
                    return out

                batch_results = asyncio.run(_run_batch())
                for idx in pending_indices:
                    res, err, used_poster_i2v = batch_results.get(idx, (None, "未知错误", False))
                    shot = shots[idx]
                    if res and res.get("path"):
                        ai_videos[idx] = res["path"]
                        if used_poster_i2v:
                            poster_i2v_count += 1
                        # 顺手把新生成的单镜写入 params 缓存，后续微调文案/字幕重出片可直接秒复用
                        p_obj = _shot_params_dict(shot)
                        p_obj["aiVideo"] = f"/media/{Path(res['path']).name}"
                        p_obj["aiProvider"] = res.get("provider") or target_provider
                        p_obj["aiModel"] = res.get("model") or target_model
                        p_obj["usedPosterI2V"] = used_poster_i2v
                        shot.params = json.dumps(p_obj, ensure_ascii=False)
                    else:
                        note_ai_failed.append(f"镜{shot.seq}({(err or '')[:40]})")
                db.commit()

        # 逐镜压字幕与编码
        for i, shot in enumerate(shots):
            duration = durations[i]
            source_video = ai_videos.get(i)
            image = resolve_image(shot.image) or resolve_image(product_image)

            if not source_video:
                if not image:
                    note_placeholder = True
                    image = str(work / f"bg_{i}.jpg")
                    _placeholder_image(image, width, height, shot.visual or shot.caption)

            clip = str(work / f"clip_{i}.mp4")
            _build_clip(
                image or "",
                shot.caption or shot.narration,
                duration,
                width,
                height,
                clip,
                camera=shot.camera,
                source_video=source_video,
            )
            clips.append(clip)

            base_p = 70 if use_ai else 0
            span_p = 20 if use_ai else 90
            task.progress = int(base_p + (i + 1) / total * span_p)
            db.commit()

        # 画面阶段结束，进入配音、BGM 与转场合成
        task.progress = 92
        bgm_label = f" + BGM({bgm})" if bgm and bgm != "none" else ""
        task.note = f"画面已就绪，正在合成配音{bgm_label}、字幕与转场"
        db.commit()

        tts_failed = 0 if tts_ok else total

        merged = str(work / "merged.mp4")
        _merge_video(
            clips,
            durations,
            [s.transition for s in shots],
            merged,
        )

        final_name = f"{task.id}.mp4"
        final_path = settings.MEDIA_DIR / final_name
        total_seconds = round(sum(durations), 1)
        bgm_path = _prepare_bgm_audio(bgm, total_seconds, work)
        actual = _mux_audio(
            merged,
            full_audio if tts_ok else None,
            total_seconds,
            str(final_path),
            bgm_audio=bgm_path,
        )

        task.output_path = final_name
        task.duration = round(actual or total_seconds, 1)
        task.status = "已完成"
        task.progress = 100
        notes: list[str] = []
        if tts_failed:
            notes.append(f"{tts_failed}/{total} 镜配音失败，已用静音/BGM 占位（画面与字幕正常）")
        if note_placeholder:
            notes.append(
                "本片有镜头用了占位画面：分镜和商品都没有配图，补图后重新出片才是真实画面"
            )
        if note_ai_failed:
            notes.append(
                f"AI 画面生成失败已退回商品图：{'、'.join(note_ai_failed)}"
            )
        task.error_msg = "；".join(notes)
        extra_parts: list[str] = []
        if used_provider_label:
            extra_parts.append(used_provider_label)
        if poster_i2v_count:
            extra_parts.append(f"海报首帧图生视频 {poster_i2v_count} 镜")
        elif not use_ai and poster_shot_count:
            extra_parts.append(f"使用 {poster_shot_count} 镜分镜海报运镜")
        if reused_count:
            extra_parts.append(f"复用 {reused_count} 镜缓存")
        if bgm_path:
            extra_parts.append(f"已混音 BGM({bgm})")
        suffix = f"（{' · '.join(extra_parts)}）" if extra_parts else ""
        task.note = f"已完成，整片耗时 {time.monotonic() - t0:.0f} 秒{suffix}"
        storyboard.status = "已完成"
        db.commit()
        logger.info(
            "render done: %s | mode=%s | provider=%s | reused=%s | bgm=%s | tts_failed=%s/%s | ai_failed=%s",
            final_path,
            visual_mode,
            used_provider_label,
            reused_count,
            bgm,
            tts_failed,
            total,
            len(note_ai_failed),
        )

    except Exception as exc:
        db.rollback()
        task.status = "失败"
        task.error_msg = str(exc)[:500]
        task.note = ""
        task.progress = 0
        db.commit()
        logger.exception("render failed: %s", exc)
    finally:
        shutil.rmtree(work, ignore_errors=True)
