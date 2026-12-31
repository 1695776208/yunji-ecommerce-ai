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
import re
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


def _probe_has_audio(path: str) -> bool:
    """用 ffprobe 检测视频文件是否包含可用音轨（原生口播模式混流前必检）。"""
    if not path or not os.path.exists(path):
        return False
    ffprobe = str(Path(ffmpeg_bin()).with_name("ffprobe.exe"))
    if not os.path.exists(ffprobe):
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_type", "-of", "csv=p=0", path,
    ]
    try:
        out = spawn(cmd, timeout=15)
        return "audio" in (out.stdout or "").lower()
    except Exception:
        return False


def _estimate_native_duration(narration: str, fallback_duration: float = 5.0) -> float:
    """原生配音/口播模式时长估算：支持 5s / 8s / 10s / 15s 档位，尊重用户显式选择的 10s / 15s 商业大片时长。"""
    if fallback_duration >= 13.0:
        return 15.0
    if fallback_duration >= 9.0:
        return 10.0
    text = re.sub(r"[\s，。！？、；：,.!?;:]+", "", (narration or "").strip())
    if not text:
        return 5.0 if fallback_duration <= 6.0 else 8.0
    est = len(text) / 5.5 + 0.8
    if est <= 5.2:
        return 5.0
    if est <= 8.2:
        return 8.0
    return 10.0


_DIGIT_ZH = str.maketrans("0123456789", "零一二三四五六七八九")
_UNIT_LOOKAHEAD = r"(?![元块毛分角万千百十亿件套个支瓶盒袋包斤克两米厘米毫米升毫升度秒分时天月年岁倍折%|％])"
_TTS_FIXED_NUMBERS = (
    # 电商平台/大促/职场常见按位朗读数字（紧跟金额/度量单位时保持数值读法，如「1688元」仍读一千六百八十八元）
    (re.compile(r"(?<!\d)1688(?!\d)" + _UNIT_LOOKAHEAD), "一六八八"),
    (re.compile(r"(?<!\d)618(?!\d)" + _UNIT_LOOKAHEAD), "六一八"),
    (re.compile(r"双11(?!\d)"), "双十一"),
    (re.compile(r"双12(?!\d)"), "双十二"),
    (re.compile(r"(?<!\d)996(?!\d)" + _UNIT_LOOKAHEAD), "九九六"),
    (re.compile(r"(?<!\d)955(?!\d)" + _UNIT_LOOKAHEAD), "九五五"),
    (re.compile(r"(?<!\d)007(?!\d)" + _UNIT_LOOKAHEAD), "零零七"),
    (re.compile(r"(?<!\d)3[Cc](?![A-Za-z])"), "三C"),
    (re.compile(r"(?<!\d)5[Gg](?![A-Za-z])"), "五G"),
    (re.compile(r"(?<!\d)4[Kk](?![A-Za-z])"), "四K"),
    (re.compile(r"(?<!\d)7\s*[xX×*]\s*24(?!\d)"), "七乘二十四"),
)
_TTS_PHONE_RE = re.compile(r"(?<!\d)(?:400[\-\s]?\d{3}[\-\s]?\d{4}|1[3-9]\d{9})(?!\d)")


def normalize_tts_text(text: str) -> str:
    """将口播文本中易被中文 TTS 错念的数字/专有名词转为标准中文读法（仅作用于配音，不影响字幕）。

    例如：
    - 「快上1688抢购」→「快上一六八八抢购」（避免念成「一千六百八十八」）
    - 「到手1688元」保持「到手1688元」（带金额单位按数值正常读）
    - 「618大促」「双11」「996打工人」→「六一八大促」「双十一」「九九六打工人」
    """
    out = (text or "").strip()
    if not out:
        return ""
    for pattern, repl in _TTS_FIXED_NUMBERS:
        out = pattern.sub(repl, out)
    # 手机号 / 400 客服号逐位朗读
    out = _TTS_PHONE_RE.sub(lambda m: re.sub(r"[\-\s]+", "", m.group(0)).translate(_DIGIT_ZH), out)
    return out


async def _tts(text: str, voice: str, out_path: str) -> float:
    import edge_tts

    spoken = normalize_tts_text(text)
    communicate = edge_tts.Communicate(spoken, voice)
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
    keep_audio: bool = False,
    fallback_audio: str | None = None,
) -> None:
    """渲染单镜片段。

    - keep_audio=False（外挂 TTS 模式）：纯视频流（-an），整片合并后再统一合音轨；
    - keep_audio=True（原生口播模式）：保留 AI 视频原声轨并统一 44.1kHz stereo AAC，
      若该镜为静态图回落或无原声轨，则采用单镜 fallback_audio 或静音轨占位，保证后续拼接不出错。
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

    if not keep_audio:
        cmd += ["-vf", vf, "-an"]
    else:
        has_src_audio = bool(source_video and _probe_has_audio(source_video))
        has_fb_audio = bool(fallback_audio and Path(fallback_audio).exists())
        if has_src_audio:
            cmd += [
                "-vf", vf,
                "-map", "0:v:0", "-map", "0:a:0",
                "-af", "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,apad",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k",
            ]
        elif has_fb_audio:
            cmd += [
                "-i", str(fallback_audio),
                "-vf", vf,
                "-map", "0:v:0", "-map", "1:a:0",
                "-af", "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,apad",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k",
            ]
        else:
            cmd += [
                "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-vf", vf,
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k",
            ]

    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-t", f"{max(duration, 0.5):.2f}",
        "-r", "30", out_path,
    ]
    _run(cmd)


def _merge_video(
    clips: list[str],
    durations: list[float],
    transitions: list[str],
    out_path: str,
    keep_audio: bool = False,
) -> None:
    """按分镜的转场合并视频片段（支持纯视频轨与带原生口播双轨）。

    - 全部「硬切/无」→ concat 直接拼（不重编码，快）
    - 任一镜有转场 → xfade（keep_audio=True 时同步 acrossfade）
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

    chain_v = "[0:v]"
    chain_a = "[0:a]"
    offset = 0.0
    parts: list[str] = []
    for i in range(1, len(clips)):
        name = wanted[i - 1]
        label_v = f"[x{i}]"
        kind = name or "fade"
        dur = t if name else 0.04
        offset += durations[i - 1] - dur
        parts.append(
            f"{chain_v}[{i}:v]xfade=transition={kind}:duration={dur}:offset={offset:.2f}{label_v}"
        )
        chain_v = label_v
        if keep_audio:
            label_a = f"[a{i}]"
            parts.append(f"{chain_a}[{i}:a]acrossfade=d={dur:.2f}:c1=tri:c2=tri{label_a}")
            chain_a = label_a

    if keep_audio:
        cmd = _ff(
            ["-y"] + inputs + [
                "-filter_complex", ";".join(parts),
                "-map", chain_v, "-map", chain_a,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k",
                "-r", "30", out_path,
            ]
        )
    else:
        cmd = _ff(
            ["-y"] + inputs + [
                "-filter_complex", ";".join(parts),
                "-map", chain_v, "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                "-r", "30", out_path,
            ]
        )
    _run(cmd, timeout=900)


def _mux_audio_native(
    video: str,
    total: float,
    out_path: str,
    bgm_audio: str | None = None,
) -> float:
    """原生口播模式混音：完整保留 0:a 原生人声，仅将可选 BGM 按 0.15 低音量柔和铺底。"""
    has_bgm = bool(bgm_audio and Path(bgm_audio).exists())
    if not has_bgm:
        shutil.copyfile(video, out_path)
        return _probe_duration(out_path) or total

    actual_v = _probe_duration(video) or total
    fade_start = max(actual_v - 1.2, 0.0)
    afilter = (
        f"[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume=1.0[v_a];"
        f"[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
        f"volume=0.15,afade=t=in:st=0:d=0.6,afade=t=out:st={fade_start:.2f}:d=1.2[b_a];"
        f"[v_a][b_a]amix=inputs=2:duration=first:dropout_transition=0,alimiter=limit=0.95[mix_a]"
    )
    cmd = _ff([
        "-y", "-i", video, "-stream_loop", "-1", "-i", str(bgm_audio),
        "-filter_complex", afilter,
        "-map", "0:v:0", "-map", "[mix_a]",
        "-c:v", "copy",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k",
        "-shortest", out_path,
    ])
    _run(cmd, timeout=600)
    return _probe_duration(out_path) or actual_v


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


def _shot_continuity(shot: StoryboardShot) -> dict[str, Any]:
    params = _shot_params_dict(shot)
    c = params.get("continuity")
    return c if isinstance(c, dict) else {}


def _extract_last_frame(video_path: str, out_jpg: str) -> bytes | None:
    """用 FFmpeg 毫秒级抽取前一镜头的高清尾帧 JPEG，用于跨镜尾帧接力（Frame Chaining）。"""
    if not video_path or not os.path.exists(video_path):
        return None
    try:
        cmd = [
            ffmpeg_bin(),
            "-y",
            "-sseof",
            "-0.15",
            "-i",
            video_path,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            out_jpg,
        ]
        spawn(cmd, timeout=20)
        p = Path(out_jpg)
        if p.exists() and p.stat().st_size > 1024:
            return p.read_bytes()
    except Exception as exc:  # noqa: BLE001
        logger.warning("extract_last_frame failed for %s: %s", video_path, exc)
    return None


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
    provider: str = "",
    continuity: dict[str, Any] | None = None,
    chained_from_prev: bool = False,
    narration: str = "",
    audio_mode: str = "tts",
) -> str:
    """按通义万相高阶 5 维导演公式构造真人商业宣传片视频提示词，支持外挂配音与模型原生口播。"""
    subject = (product_title or "商品").strip()[:50]
    cam = f"，镜头运动：{camera.strip()}" if (camera or "").strip() else ""
    p = (provider or "").strip().lower()
    cont = continuity or {}
    char_anchor = str(cont.get("characterAnchor") or "").strip()[:90]
    scene_anchor = str(cont.get("sceneAnchor") or "").strip()[:100]
    bridge = str(cont.get("bridge") or "").strip()[:60]
    action_arc = str(cont.get("actionArc") or "").strip()[:90]
    realism = str(cont.get("realismStyle") or "").strip()[:110] or (
        "35mm 电影胶片实拍质感，自然窗光与真实环境阴影，真实皮肤纹理与衣物自然褶皱，浅景深光学虚化，轻微手持呼吸感"
    )
    needs_product = cont.get("needsProduct", True) is not False
    use_native_speech = (audio_mode or "tts").strip().lower() == "native"
    spoken_line = normalize_tts_text(narration) if narration else ""
    is_multi_shot_script = any(
        k in (visual or "")
        for k in ("多镜头", "镜头1", "镜头 1", "第1个镜头", "[0-", "【0-", "切至")
    )
    is_host_talking = any(
        k in (visual or "")
        for k in ("面对镜头", "对着镜头", "博主", "主播", "开口", "微笑介绍", "出镜讲解")
    )
    if use_native_speech and spoken_line:
        if is_host_talking:
            speech_tail = (
                f"出镜人物面对镜头亲切微笑、自然流畅地用清晰标准中文普通话口播：“{spoken_line}”，"
                "口型精准同步、吐字清晰生动、手势贴合商品演示，伴随轻柔质感背景音乐。"
            )
        else:
            speech_tail = (
                f"配以电影级高级质感中文商业广告旁白：“{spoken_line}”，"
                "声线温润清澈、节奏舒缓有力，伴随贴合画面动作的细腻物理音效与高级极简广告配乐。"
            )
    elif use_native_speech:
        speech_tail = (
            "原生音频必须清晰、标准、自然地用中文普通话完整朗读出剧本双引号内的全部商品讲解与口播台词（音色亲切清澈、节奏贴合每个镜头画面，若有人物面对镜头说话则口型精准同步），"
            "同时搭配轻柔克制的质感背景音乐与真实细节音效，无杂音。"
        )
    else:
        speech_tail = "无旁白对白（No dialogue）。"

    # 仅给高上限模型（通义万相/Google）注入完整导演圣经，智谱 512 字符上限走精炼版避免截断
    rich_mode = p in {"dashscope", "google", "google_veo"}
    anchor_bits: list[str] = []
    if rich_mode:
        if char_anchor:
            anchor_bits.append(f"固定主角：{char_anchor}")
        if scene_anchor:
            anchor_bits.append(f"固定实拍场景：{scene_anchor}")
        if bridge:
            anchor_bits.append(f"镜头衔接：{bridge}")
        if action_arc:
            anchor_bits.append(f"起落幅动作：{action_arc}")
    anchor_str = ("；".join(anchor_bits) + "。") if anchor_bits else ""
    realism_guard = (
        f"摄影质感：{realism}；严禁AI塑料磨皮感、严禁影楼假棚拍光、严禁人物畸变或穿模。"
        if rich_mode
        else "人物动作自然真实、光影柔和流畅。"
    )

    if chained_from_prev and with_reference_image:
        return (
            f"无缝衔接上一镜头末帧画面，保持同一主角相貌/发型/穿搭、同一实拍空间道具与自然光影完全连续不变，单一连贯镜头无切镜。"
            f"{anchor_str}本镜动态演绎：{visual.strip()}{cam}。"
            f"{f'画面中的商品「{subject}」外观配色保持连贯一致。' if needs_product else ''}"
            f"{realism_guard}严禁出现任何文字、字幕、标签、价格、logo、水印或边框。{speech_tail}"
        )
    if with_reference_image and from_poster:
        return (
            f"以首帧画面为自然起点，保持人物相貌、场景环境与商品「{subject}」的外观、配色和材质完全一致，单一连贯镜头无切镜。"
            f"{anchor_str}真实宣传片动态演绎：{visual.strip()}{cam}。"
            f"{realism_guard}严禁出现任何文字、字幕、标签、价格、logo、水印或边框，画面干净真实。{speech_tail}"
        )
    if with_reference_image:
        shot_lead = (
            "多镜头高级商业品牌广告大片（multi-shot commercial film，统一场景影调与商品外观，按时间戳丝滑剪辑切换）。"
            if is_multi_shot_script
            else "单一连贯实拍宣传片镜头，无画面切镜（single continuous shot, no scene cuts）。"
        )
        extra_r2v = (
            "参考图片中的商品作为主角融入真实高级光影与使用场景，绝不让商品孤立停留在生硬白底上。"
            if p == "dashscope" and needs_product
            else ""
        )
        return (
            f"{shot_lead}"
            f"{anchor_str}真实商业广告拍摄质感：{visual.strip()}{cam}。"
            f"{f'主体商品为「{subject}」，严格保持参考图片中商品的颜色、造型、材质与细节一致。' if needs_product else ''}{extra_r2v}"
            f"{realism_guard}严禁生成任何文字、字幕、标题、价格标签、认证徽章、logo、水印或边框。{speech_tail}"
        )
    return (
        f"单一连贯实拍宣传片镜头，无画面切镜（single continuous shot, no scene cuts）。"
        f"{anchor_str}真实生活/办公场景电商广告画面：{visual.strip()}{cam}。"
        f"{f'围绕商品「{subject}」演绎真实使用体验。' if needs_product else ''}"
        f"{realism_guard}画面中不出现任何文字、字幕、标题、标签、logo、水印、边框。{speech_tail}"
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
    """解析商品参考图：优先使用去字后的无字高清参考图（cleanRefImage），避免 1688 促销字污染画面。"""
    product_image = ""
    clean_ref = ""
    if storyboard.product_id:
        from app.models import Product

        product = db.get(Product, storyboard.product_id)
        if product:
            if product.extra:
                try:
                    ex = json.loads(product.extra)
                    if isinstance(ex, dict) and ex.get("cleanRefImage"):
                        clean_ref = str(ex["cleanRefImage"]).strip()
                except json.JSONDecodeError:
                    pass
            if product.image:
                product_image = product.image
    if clean_ref and resolve_image(clean_ref):
        return clean_ref
    if (storyboard.cover or "").strip().startswith("/uploads/clean-ref-") and resolve_image(storyboard.cover):
        return storyboard.cover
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
    chain_frames: bool = True,
    audio_mode: str = "tts",
) -> dict[str, Any]:
    """为单个镜头独立生成 AI 视频片段并写入 shot.params 缓存，支持跨镜尾帧衔接、导演圣经与原生口播。"""
    from app.services import video_gen

    target_provider = video_gen.resolve_provider(provider or None, model or None)
    target_model = (model or "").strip() or video_gen.default_model(target_provider)
    if not video_gen.is_configured(target_provider):
        raise video_gen.VideoNotConfigured(video_gen.reason_unavailable(target_provider))

    want_native = (audio_mode or "tts").strip().lower() == "native"
    use_native = want_native and video_gen.supports_native_audio(target_provider, target_model)
    effective_audio_mode = "native" if use_native else "tts"

    continuity = _shot_continuity(shot)
    shot_params = _shot_params_dict(shot)
    has_poster = _shot_has_poster(shot)
    use_ref = _parse_bool_mode(
        use_product_image,
        has_poster or video_gen.supports_reference_image(target_provider, target_model),
    )

    img_bytes: bytes | None = None
    img_mime = "image/jpeg"
    used_poster_i2v = False
    chained_from_prev = False

    # 若开启尾帧接力、本镜标记了动作顺接、未手动上传本地图片且上一镜已有视频，抽上一镜高清尾帧当本镜首帧！
    if (
        chain_frames
        and use_ref
        and continuity.get("chainFromPrev")
        and shot_params.get("posterProvider") != "upload"
    ):
        ordered_shots = sorted(storyboard.shots, key=lambda x: x.seq)
        prev_shot = next((s for s in reversed(ordered_shots) if s.seq < shot.seq), None)
        if prev_shot is not None:
            prev_video = resolve_media_video(_shot_params_dict(prev_shot).get("aiVideo"))
            if prev_video:
                tmp_jpg = str(settings.MEDIA_DIR / f"_chain-{shot.id}-{uuid.uuid4().hex[:6]}.jpg")
                try:
                    frame_bytes = _extract_last_frame(prev_video, tmp_jpg)
                    if frame_bytes:
                        img_bytes = frame_bytes
                        img_mime = "image/jpeg"
                        chained_from_prev = True
                finally:
                    try:
                        os.remove(tmp_jpg)
                    except OSError:
                        pass

    if not chained_from_prev and use_ref:
        product_image = _resolve_product_image(db, storyboard)
        shot_img = resolve_image(shot.image)
        # 绝不把带卖点文字的商品海报（poster-ecom-*）当作视频首帧
        if shot_img and Path(shot_img).name.startswith("poster-ecom-"):
            shot_img = None
        # 痛点镜（needsProduct=False）若无专属真人剧照，绝不回落白底商品图
        if shot_img:
            img_path = shot_img
        elif continuity.get("needsProduct", True) is False:
            img_path = None
        else:
            img_path = resolve_image(product_image)
        img_bytes, img_mime = load_image_bytes(img_path) if img_path else (None, "image/jpeg")
        used_poster_i2v = bool(img_bytes and has_poster and shot_img)

    visual_desc = (shot.visual or "").strip() or (shot.caption or "").strip() or (shot.narration or "").strip()
    if not visual_desc and not img_bytes:
        raise video_gen.VideoGenError("当前镜头的画面描述与商品图均为空，请先填写画面描述")

    shot_dur = (
        _estimate_native_duration(shot.narration, float(shot.duration or 5.0))
        if use_native
        else float(shot.duration or 5.0)
    )
    prompt = _ai_shot_prompt(
        visual_desc,
        storyboard.product_title,
        camera=shot.camera,
        with_reference_image=bool(img_bytes),
        from_poster=used_poster_i2v,
        provider=target_provider,
        continuity=continuity,
        chained_from_prev=chained_from_prev,
        narration=shot.narration or "",
        audio_mode=effective_audio_mode,
    )
    res = await video_gen.generate(
        prompt,
        image_bytes=img_bytes,
        mime=img_mime,
        model=target_model,
        provider=target_provider,
        aspect_ratio=storyboard.ratio or "9:16",
        duration=shot_dur,
        enable_audio=use_native,
    )

    video_name = Path(res["path"]).name
    video_url = f"/media/{video_name}"
    params = _shot_params_dict(shot)

    params["aiVideo"] = video_url
    params["aiProvider"] = res.get("provider") or target_provider
    params["aiModel"] = res.get("model") or target_model
    params["useProductImage"] = bool(img_bytes)
    params["usedPosterI2V"] = used_poster_i2v
    params["chainedFromPrev"] = chained_from_prev
    params["audioMode"] = effective_audio_mode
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
        "chainedFromPrev": chained_from_prev,
        "audioMode": effective_audio_mode,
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
    chain_frames: bool = True,
    audio_mode: str = "tts",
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

        # 判定是否启用「模型原生口播模式（带口型同步）」
        use_ai = visual_mode == "ai"
        want_native = (audio_mode or "tts").strip().lower() == "native"
        use_native_audio = False
        if use_ai and want_native:
            from app.services import video_gen as _vg

            _tp = _vg.resolve_provider(video_provider or None, video_model or None)
            _tm = (video_model or "").strip() or _vg.default_model(_tp)
            use_native_audio = _vg.supports_native_audio(_tp, _tm)
        effective_audio_mode = "native" if use_native_audio else "tts"

        narrations = [s.narration.strip() for s in shots]
        full_text = "，".join([n for n in narrations if n])
        full_audio = str(work / "full.mp3")
        tts_ok = False
        full_duration = 0.0

        if use_native_audio:
            # 原生口播模式跳过整段 edge-tts，按字数映射 5s / 8s / 10s 档位防台词截断
            durations = [
                _estimate_native_duration(s.narration, float(s.duration or 5.0))
                for s in shots
            ]
        else:
            # 外挂配音模式：整段一次性 TTS，再用实际音频时长按字数权重回写时间轴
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
        used_provider_label = ""
        poster_i2v_count = 0
        poster_shot_count = sum(1 for s in shots if _shot_has_poster(s))

        if not use_ai:
            # 极速海报模式下也尊重用户为单镜手动上传的本地实拍视频片段
            for i, shot in enumerate(shots):
                p_obj = _shot_params_dict(shot)
                if p_obj.get("aiProvider") == "upload":
                    cached_path = resolve_media_video(p_obj.get("aiVideo"))
                    if cached_path:
                        ai_videos[i] = cached_path
                        reused_count += 1

        if use_ai:
            from app.services import video_gen

            target_provider = video_gen.resolve_provider(video_provider or None, video_model or None)
            target_model = (video_model or "").strip() or video_gen.default_model(target_provider)
            used_provider_label = f"{target_provider}/{target_model}"
            concurrency = video_gen.recommended_concurrency(target_provider, target_model)
            provider_default_ref = video_gen.supports_reference_image(target_provider, target_model)

            # 1) 检查单镜已有 AI 视频缓存（原生口播模式下不误复用静音缓存）
            pending_indices: list[int] = []
            for i, shot in enumerate(shots):
                cached_path = None
                if reuse_cached:
                    p_obj = _shot_params_dict(shot)
                    cand_path = resolve_media_video(p_obj.get("aiVideo"))
                    if cand_path:
                        if use_native_audio and p_obj.get("aiProvider") != "upload":
                            if p_obj.get("audioMode") == "native" or _probe_has_audio(cand_path):
                                cached_path = cand_path
                        else:
                            cached_path = cand_path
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

                has_chain_plan = chain_frames and any(
                    _shot_continuity(shots[idx]).get("chainFromPrev") for idx in pending_indices
                )
                eff_concurrency = 1 if has_chain_plan else concurrency

                async def _run_batch() -> dict[int, tuple[dict[str, Any] | None, str | None, bool, bool]]:
                    sem = asyncio.Semaphore(eff_concurrency)
                    out: dict[int, tuple[dict[str, Any] | None, str | None, bool, bool]] = {}
                    live_videos: dict[int, str] = {k: v for k, v in ai_videos.items() if v}

                    async def _one(idx: int) -> None:
                        nonlocal done_ai
                        shot = shots[idx]
                        continuity = _shot_continuity(shot)
                        shot_params = _shot_params_dict(shot)
                        has_poster = _shot_has_poster(shot)
                        shot_use_ref = _parse_bool_mode(
                            use_product_image,
                            has_poster or provider_default_ref,
                        )
                        img_bytes: bytes | None = None
                        img_mime = "image/jpeg"
                        used_poster_i2v = False
                        chained_from_prev = False

                        if (
                            chain_frames
                            and shot_use_ref
                            and continuity.get("chainFromPrev")
                            and shot_params.get("posterProvider") != "upload"
                            and idx > 0
                            and live_videos.get(idx - 1)
                        ):
                            chain_jpg = os.path.join(work, f"chain_{idx}.jpg")
                            frame_bytes = _extract_last_frame(live_videos[idx - 1], chain_jpg)
                            if frame_bytes:
                                img_bytes = frame_bytes
                                img_mime = "image/jpeg"
                                chained_from_prev = True

                        if not chained_from_prev and shot_use_ref:
                            shot_img = resolve_image(shot.image)
                            if shot_img and Path(shot_img).name.startswith("poster-ecom-"):
                                shot_img = None
                            if shot_img:
                                img_path = shot_img
                            elif continuity.get("needsProduct", True) is False:
                                img_path = None
                            else:
                                img_path = resolve_image(product_image)
                            img_bytes, img_mime = (
                                load_image_bytes(img_path) if img_path else (None, "image/jpeg")
                            )
                            used_poster_i2v = bool(img_bytes and has_poster and shot_img)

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
                            provider=target_provider,
                            continuity=continuity,
                            chained_from_prev=chained_from_prev,
                            narration=shot.narration or "",
                            audio_mode=effective_audio_mode,
                        )
                        def _on_cloud_progress(cloud_status: str, elapsed_s: float, remote_tid: str = "") -> None:
                            st_zh = {
                                "PENDING": "云端排队中",
                                "RUNNING": "云端正在渲染视频",
                                "SUCCEEDED": "云端渲染完成，正在下载成片",
                            }.get(cloud_status, f"云端状态 {cloud_status}")
                            # 平滑推进进度条（10% -> 82%），避免单镜长时间渲染时页面假死在 5%
                            if total == 1:
                                est_total = 180.0 if ("wan2.7" in target_model.lower() or durations[idx] >= 12) else 75.0
                                pct = min(84, max(10, int(10 + (elapsed_s / est_total) * 72)))
                                if cloud_status == "SUCCEEDED":
                                    pct = 88
                                task.progress = max(task.progress or 0, pct)
                            task.note = (
                                f"[{target_provider}/{target_model}] {st_zh}（已用 {int(elapsed_s)} 秒"
                                + (f"，任务 {remote_tid[:8]}" if remote_tid else "")
                                + "）"
                            )
                            db.commit()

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
                                    enable_audio=use_native_audio,
                                    on_progress=_on_cloud_progress,
                                )
                                if res and res.get("path"):
                                    live_videos[idx] = res["path"]
                                out[idx] = (res, None, used_poster_i2v, chained_from_prev)
                            except Exception as exc:  # noqa: BLE001  单镜失败不拖垮整片
                                logger.warning("AI 画面生成失败（镜 %s）：%s", shot.seq, exc)
                                out[idx] = (None, str(exc), used_poster_i2v, chained_from_prev)
                            finally:
                                done_ai += 1
                                task.progress = int(done_ai / total * 70)
                                task.note = _ai_shot_note(
                                    done_ai,
                                    total,
                                    target_provider,
                                    target_model,
                                    time.monotonic() - t0,
                                    eff_concurrency,
                                )
                                db.commit()

                    if has_chain_plan:
                        # 存在跨镜尾帧衔接时严格按镜头顺序生成，保证后镜拿到前镜真实末帧
                        for idx in sorted(pending_indices):
                            await _one(idx)
                    else:
                        await asyncio.gather(*(_one(idx) for idx in pending_indices))
                    return out

                batch_results = asyncio.run(_run_batch())
                for idx in pending_indices:
                    res, err, used_poster_i2v, chained_from_prev = batch_results.get(
                        idx, (None, "未知错误", False, False)
                    )
                    shot = shots[idx]
                    if res and res.get("path"):
                        ai_videos[idx] = res["path"]
                        if used_poster_i2v:
                            poster_i2v_count += 1
                        # 顺手把新生成的单镜写入 params 缓存，后续微调文案/字幕重出片可直接秒复用
                        p_obj = _shot_params_dict(shot)
                        p_obj["aiVideo"] = f"/media/{Path(res['path']).name}"
                        p_obj["chainedFromPrev"] = chained_from_prev
                        p_obj["aiProvider"] = res.get("provider") or target_provider
                        p_obj["aiModel"] = res.get("model") or target_model
                        p_obj["usedPosterI2V"] = used_poster_i2v
                        p_obj["audioMode"] = effective_audio_mode
                        shot.params = json.dumps(p_obj, ensure_ascii=False)
                    else:
                        note_ai_failed.append(f"镜{shot.seq}({(err or '')[:160]})")
                db.commit()

        # 一镜到底 AI 原生口播快速直出：单镜已成功生成带原声视频时，彻底跳过 FFmpeg 硬烧字幕与重编码，原画质无损输出
        final_name = f"{task.id}.mp4"
        final_path = settings.MEDIA_DIR / final_name
        if use_native_audio and total == 1 and ai_videos.get(0):
            src_one = ai_videos[0]
            actual_dur = round(_probe_duration(src_one) or durations[0], 1)
            durations[0] = actual_dur
            shots[0].duration = actual_dur
            bgm_path = _prepare_bgm_audio(bgm, actual_dur, work)
            if bgm_path:
                actual = _mux_audio_native(src_one, actual_dur, str(final_path), bgm_audio=bgm_path)
            else:
                shutil.copyfile(src_one, str(final_path))
                actual = actual_dur
            task.output_path = final_name
            task.duration = round(actual or actual_dur, 1)
            task.status = "已完成"
            task.progress = 100
            task.error_msg = ""
            task.note = f"一镜到底 AI 原生口播宣传片已出片（{used_provider_label} · 原画质无字幕直出）"
            storyboard.status = "已完成"
            db.commit()
            return

        # 逐镜编码（AI 原生模式绝不烧录土味 FFmpeg 字幕；若某镜回落静态图则单独 edge-tts 补音兜底）
        native_fallback_tts_failed = 0
        for i, shot in enumerate(shots):
            duration = durations[i]
            source_video = ai_videos.get(i)
            image = resolve_image(shot.image) or resolve_image(product_image)

            fb_audio: str | None = None
            if use_native_audio and source_video:
                actual_clip_dur = _probe_duration(source_video)
                if actual_clip_dur and actual_clip_dur >= 1.0:
                    duration = round(actual_clip_dur, 1)
                    durations[i] = duration
                    shot.duration = duration
            elif use_native_audio and not source_video and (shot.narration or "").strip():
                fb_path = str(work / f"fb_tts_{i}.mp3")
                ok_fb, fb_dur = _tts_with_retry(shot.narration.strip(), storyboard.voice, fb_path)
                if ok_fb:
                    fb_audio = fb_path
                    if fb_dur > duration:
                        duration = round(fb_dur, 1)
                        durations[i] = duration
                        shot.duration = duration
                else:
                    native_fallback_tts_failed += 1

            if not source_video:
                if not image:
                    note_placeholder = True
                    image = str(work / f"bg_{i}.jpg")
                    _placeholder_image(image, width, height, shot.visual or shot.caption)

            clip = str(work / f"clip_{i}.mp4")
            _build_clip(
                image or "",
                "" if (use_native_audio or use_ai) else (shot.caption or shot.narration),
                duration,
                width,
                height,
                clip,
                camera=shot.camera,
                source_video=source_video,
                keep_audio=use_native_audio,
                fallback_audio=fb_audio,
            )
            clips.append(clip)

            base_p = 70 if use_ai else 0
            span_p = 20 if use_ai else 90
            task.progress = int(base_p + (i + 1) / total * span_p)
            db.commit()

        # 画面阶段结束，进入配音、BGM 与转场合成
        task.progress = 92
        bgm_label = f" + BGM({bgm})" if bgm and bgm != "none" else ""
        task.note = (
            f"画面已就绪，正在合成原生口播{bgm_label}"
            if use_native_audio
            else f"画面已就绪，正在合成配音{bgm_label}与转场"
        )
        db.commit()

        tts_failed = native_fallback_tts_failed if use_native_audio else (0 if tts_ok else total)

        merged = str(work / "merged.mp4")
        _merge_video(
            clips,
            durations,
            [s.transition for s in shots],
            merged,
            keep_audio=use_native_audio,
        )

        total_seconds = round(sum(durations), 1)
        bgm_path = _prepare_bgm_audio(bgm, total_seconds, work)
        if use_native_audio:
            actual = _mux_audio_native(
                merged,
                total_seconds,
                str(final_path),
                bgm_audio=bgm_path,
            )
        else:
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
