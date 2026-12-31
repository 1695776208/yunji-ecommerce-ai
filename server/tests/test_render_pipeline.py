"""渲染链路回归测试：运镜 / 转场 / 音频对齐。

早期版本的问题是「分镜写得再细，成片一律同一张图缓慢放大」——
visual / camera / transition 三个字段根本没进滤镜。这里用真实 FFmpeg 出片锁死三件事：

1. 不同运镜必须产生**可测量的不同运动**（首末帧差异各不相同）；
2. 转场必须真的发生在镜与镜之间，且 offset 不能越过片段末尾（否则卡帧/黑帧）；
3. 转场吃掉的重叠时长不能让最后一句配音被截断（视频定格补足）。

运行：
    cd server && python -m unittest tests.test_render_pipeline -v
"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from app.services import render

RES = (1080, 1920)


def _ffmpeg_ok() -> bool:
    ok, _ = render.check_ffmpeg()
    return ok


def _ffprobe_json(path: str) -> dict:
    import json
    import subprocess

    probe = Path(render.ffmpeg_bin()).with_name("ffprobe.exe")
    exe = str(probe) if probe.exists() else "ffprobe"
    out = subprocess.run(
        [exe, "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    return json.loads(out.stdout or "{}")


def _duration(path: str) -> float:
    return round(float(_ffprobe_json(path).get("format", {}).get("duration", 0)), 2)


def _centered_pixel(path: str, t: float) -> tuple[int, int, int]:
    """抽第 t 秒的一帧，返回中心像素 RGB。转场混合会让两个通道同时非零。"""
    import subprocess
    from PIL import Image

    with tempfile.TemporaryDirectory() as tmp:
        frame = str(Path(tmp) / "f.png")
        subprocess.run(
            [render.ffmpeg_bin(), "-y", "-ss", f"{t:.2f}", "-i", path,
             "-frames:v", "1", frame],
            capture_output=True, timeout=60, check=True,
        )
        with Image.open(frame) as img:
            rgb = img.convert("RGB")
            return rgb.getpixel((RES[0] // 2, RES[1] // 2))


def _mean_abs_diff(path_a: str, path_b: str) -> float:
    from PIL import Image, ImageChops, ImageStat

    with Image.open(path_a) as a, Image.open(path_b) as b:
        diff = ImageChops.difference(a.convert("L"), b.convert("L"))
        return round(ImageStat.Stat(diff).mean[0], 3)


class CameraTests(unittest.TestCase):
    """运镜归一化：模型写的词必须落到真实轨迹，不能静默退化成中景。"""

    def test_alias_normalized(self):
        cases = {
            "近景": "特写",
            "微距": "特写",
            "推近": "特写",
            "远景": "全景",
            "拉远": "全景",
            "俯视": "俯拍",
            "缓慢俯拍特写": "特写",  # 复合描述：景别词优先于机位词
            "中景": "中景",
            "特写": "特写",
            "": render.DEFAULT_CAMERA,
            "乱写的一个词": render.DEFAULT_CAMERA,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(render._normalize_camera(raw), expected)

    def test_each_camera_has_distinct_expression(self):
        frames = 60
        exprs = {name: render._camera_filter(name, frames) for name in render.CAMERA_MOVES}
        self.assertEqual(len(set(exprs.values())), len(exprs), "四种运镜的滤镜不能重复")


@unittest.skipUnless(_ffmpeg_ok(), "FFmpeg 不可用")
class RenderOutputTests(unittest.TestCase):
    """真实出片：运镜有运动、转场有混合、音频不被截断。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="render_test_")
        cls.path = Path(cls.tmp)
        # 棋盘格输入图：平地一块纯色无法判断 zoompan 是否真的在动
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (720, 1280), (28, 32, 48))
        d = ImageDraw.Draw(img)
        step = 80
        for yy in range(0, 1280, step):
            for xx in range(0, 720, step):
                if (xx // step + yy // step) % 2 == 0:
                    d.rectangle([xx, yy, xx + step - 1, yy + step - 1], fill=(240, 240, 240))
        cls.image = str(cls.path / "grid.jpg")
        img.save(cls.image, "JPEG", quality=95)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_camera_moves_are_visible_and_distinct(self):
        """四种运镜必须真的让画面动起来，且运动各不相同。"""
        diffs: dict[str, float] = {}
        for name in ("特写", "中景", "全景", "俯拍"):
            clip = str(self.path / f"cam_{name}.mp4")
            render._build_clip(self.image, "", 2.0, *RES, clip, camera=name)
            self.assertGreater(_duration(clip), 1.5, f"{name} 片段时长异常")

            first = str(self.path / f"{name}_0.png")
            last = str(self.path / f"{name}_e.png")
            for ts, out in ((0.0, first), (1.8, last)):
                import subprocess

                subprocess.run(
                    [render.ffmpeg_bin(), "-y", "-ss", f"{ts}", "-i", clip,
                     "-frames:v", "1", out],
                    capture_output=True, timeout=60, check=True,
                )
            motion = _mean_abs_diff(first, last)
            self.assertGreater(motion, 1.0, f"{name} 运镜几乎没动（diff={motion}），分镜字段没生效")
            diffs[name] = motion

        self.assertEqual(
            len(set(diffs.values())), 4, f"四种运镜的运动幅度应各不相同，实测 {diffs}"
        )

    def test_transition_offsets_and_blend(self):
        """转场必须落在镜内、真的混合，且总时长按重叠扣减。"""
        import subprocess

        clips = []
        for color in ("0xff0000", "0x00ff00"):
            clip = str(self.path / f"c_{color}.mp4")
            subprocess.run(
                [render.ffmpeg_bin(), "-y", "-f", "lavfi",
                 "-i", f"color=c={color}:s={RES[0]}x{RES[1]}:d=2:r=30",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                 "-pix_fmt", "yuv420p", clip],
                capture_output=True, timeout=120, check=True,
            )
            clips.append(clip)

        merged = str(self.path / "merge.mp4")
        durations = [2.0, 2.0]
        render._merge_video(clips, durations, ["硬切", "淡入淡出"], merged)

        # offset = 2.0 - 0.4 = 1.6，成片 = 1.6 + 2.0 = 3.6（而不是 4.0）
        dur = _duration(merged)
        self.assertAlmostEqual(dur, 3.6, delta=0.2, msg=f"转场重叠未扣减，成片 {dur}s")

        r, g, b = _centered_pixel(merged, 1.8)
        self.assertGreater(r, 20, f"转场帧未出现红绿混合（R={r}）")
        self.assertGreater(g, 20, f"转场帧未出现红绿混合（G={g}）")

        # 转场结束后应是纯净的绿
        r2, g2, _ = _centered_pixel(merged, 3.2)
        self.assertGreater(g2, 150, f"转场后画面不是第二镜（G={g2}）")
        self.assertLess(r2, 60, f"转场后仍残留第一镜内容（R={r2}）")

    def test_audio_pads_short_video(self):
        """视频轨被转场削短时，要用定格补足，不能截掉最后一句配音。"""
        import subprocess

        video = str(self.path / "short.mp4")
        subprocess.run(
            [render.ffmpeg_bin(), "-y", "-f", "lavfi",
             "-i", f"color=c=0x00ff00:s={RES[0]}x{RES[1]}:d=2:r=30",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
             "-pix_fmt", "yuv420p", video],
            capture_output=True, timeout=120, check=True,
        )
        audio = str(self.path / "long.mp3")
        subprocess.run(
            [render.ffmpeg_bin(), "-y", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=3.5", "-c:a", "libmp3lame", audio],
            capture_output=True, timeout=60, check=True,
        )

        out = str(self.path / "muxed.mp4")
        actual = render._mux_audio(video, audio, 3.5, out)

        self.assertAlmostEqual(actual, 3.5, delta=0.25, msg=f"成片时长 {actual}s，配音被截断")
        info = _ffprobe_json(out)
        kinds = {s.get("codec_type") for s in info.get("streams", [])}
        self.assertEqual(kinds, {"video", "audio"}, "成片必须同时有画面和音轨")
        # 尾部应是定格画面而非黑帧
        r, g, _ = _centered_pixel(out, 3.2)
        self.assertGreater(g, 100, f"补足段是黑帧而不是定格（G={g}）")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class ShotNoteText(unittest.TestCase):
    """进度说明必须说清「做完几镜、等了多久、走的哪条通道」，否则用户会把等待当故障。"""

    def test_note_names_shot_and_elapsed(self):
        from app.services.render import _ai_shot_note

        s = _ai_shot_note(1, 5, "google", "gemini-omni-1.2-flash", 47.6)
        self.assertIn("已完成 1/5 镜", s)
        self.assertIn("google/gemini-omni-1.2-flash", s)
        self.assertIn("48 秒", s)

    def test_note_marks_concurrency(self):
        from app.services.render import _ai_shot_note

        # 并发 2 要和串行区分开，否则看不出为什么两镜一起推进
        self.assertIn("2路并发", _ai_shot_note(0, 3, "google", "m", 5, concurrency=2))
        self.assertIn("串行", _ai_shot_note(0, 3, "google", "m", 5, concurrency=1))

    def test_note_never_exceeds_total(self):
        from app.services.render import _ai_shot_note

        # 越界的完成数不能报出「已完成 9/5 镜」这种不存在的进度
        self.assertIn("已完成 5/5 镜", _ai_shot_note(8, 5, "google", "m", 1))
        # 空分镜（total=0）也不能出现 0/0
        self.assertIn("已完成 0/1 镜", _ai_shot_note(0, 0, "google", "m", 1))
