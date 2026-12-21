"""AI 补全话术：只填空字段，绝不覆盖用户已填内容、绝不改动镜头结构。"""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.services import shot_writer, validator


def shot(seq, **kw):
    base = {
        "seq": seq, "start": 0.0, "duration": 3.0, "visual": "", "narration": "",
        "caption": "", "camera": "中景", "transition": "硬切", "type": "image", "params": {},
    }
    base.update(kw)
    return base


class TestFillLimit(unittest.TestCase):
    def test_limit_follows_duration(self):
        # 每镜口播上限 = 时长 × 4.5 字
        self.assertEqual(shot_writer._fill_limit(4.0), 18)
        self.assertEqual(shot_writer._fill_limit(2.0), 9)

    def test_limit_has_floor_and_ceiling(self):
        self.assertEqual(shot_writer._fill_limit(0.5), 6)      # 下限 6 字
        self.assertEqual(shot_writer._fill_limit(60.0), shot_writer.MAX_NARRATION)


class TestFillMissing(unittest.IsolatedAsyncioTestCase):
    async def _run(self, shots, llm_shots):
        fake = {"shots": llm_shots, "rationale": "补全思路"}
        with patch.object(shot_writer.llm, "chat_json", new=AsyncMock(return_value=fake)):
            return await shot_writer.fill_missing(shots, "保温杯", [], [], "9:16")

    async def test_nothing_to_fill_returns_empty(self):
        shots = [shot(1, narration="已有口播", caption="已有字幕", visual="已有画面")]
        result = await self._run(shots, [{"seq": 1, "narration": "模型多写的"}])
        self.assertEqual(result["filled"], 0)
        self.assertEqual(result["updates"], {})

    async def test_only_empty_fields_filled(self):
        shots = [shot(1, narration="用户写的口播", visual="用户写的画面")]
        result = await self._run(
            shots, [{"seq": 1, "visual": "模型画面", "narration": "模型口播", "caption": "模型字幕"}]
        )
        patch_ = result["updates"][1]
        # 用户填过的 visual / narration 不在补丁里，只补 caption
        self.assertNotIn("visual", patch_)
        self.assertNotIn("narration", patch_)
        self.assertEqual(patch_["caption"], "模型字幕")

    async def test_narration_clipped_to_duration(self):
        shots = [shot(1, duration=2.0)]  # 上限 9 字
        result = await self._run(shots, [{"seq": 1, "narration": "这是一句非常非常长的口播文案远超上限"}])
        self.assertLessEqual(len(result["updates"][1]["narration"]), 9 + 1)  # +1 为省略号

    async def test_model_cannot_invent_shots(self):
        shots = [shot(1), shot(2)]
        result = await self._run(
            shots,
            [
                {"seq": 1, "narration": "一"},
                {"seq": 2, "narration": "二"},
                {"seq": 99, "narration": "越界镜头"},  # 必须被丢弃
            ],
        )
        self.assertEqual(set(result["updates"].keys()), {1, 2})

    async def test_duplicate_seq_ignored(self):
        shots = [shot(1)]
        result = await self._run(shots, [{"seq": 1, "narration": "第一版"}, {"seq": 1, "narration": "第二版"}])
        self.assertEqual(result["updates"][1]["narration"], "第一版")

    async def test_caption_falls_back_to_narration(self):
        shots = [shot(1)]
        result = await self._run(shots, [{"seq": 1, "narration": "口播文案"}])
        self.assertEqual(result["updates"][1]["caption"], "口播文案")

    async def test_empty_model_reply(self):
        result = await self._run([shot(1)], [])
        self.assertEqual(result["filled"], 0)

    async def test_first_shot_with_seq_zero_is_filled(self):
        """回归：seq 从 0 开始，曾因 `if not seq` 把第 1 镜漏掉，5 镜只补了 4 镜。"""
        shots = [shot(i) for i in range(5)]
        result = await self._run(shots, [{"seq": i, "narration": f"口播{i}"} for i in range(5)])
        self.assertEqual(set(result["updates"].keys()), {0, 1, 2, 3, 4})
        self.assertEqual(result["filled"], 5)


class TestValidatorFlagsSilentVideo(unittest.TestCase):
    """门禁原先完全不检查口播是否为空，无声视频能一路通过。"""

    def test_empty_narration_warns_per_shot(self):
        f = validator.validate({"facts": [], "shots": [shot(1, caption="字幕")]})
        self.assertTrue(any("没有口播文案" in x["problem"] for x in f))

    def test_all_empty_warns_whole_film(self):
        f = validator.validate({"facts": [], "shots": [shot(1), shot(2)]})
        self.assertTrue(any(x["where"] == "整片" and "没有声音" in x["problem"] for x in f))

    def test_no_warning_when_narration_present(self):
        f = validator.validate({"facts": [], "shots": [shot(1, narration="有口播")]})
        self.assertFalse(any("没有口播文案" in x["problem"] for x in f))
        self.assertFalse(any("没有声音" in x["problem"] for x in f))

    def test_silent_warning_does_not_block(self):
        # 只是提醒，不能拦住出片（用户可能就想要无声卡点视频）
        f = validator.validate({"facts": [], "shots": [shot(1), shot(2)]})
        self.assertFalse(validator.blocking(f))

    def test_duration_budget_still_checked_when_silent(self):
        """回归：曾因 elif 写错，导致无口播时总时长检查被跳过。"""
        shots = [shot(i, duration=9.0, start=i * 9.0) for i in range(7)]  # 63s
        f = validator.validate({"facts": [], "shots": shots})
        self.assertTrue(validator.blocking(f), f"63s 应拦截，实际：{f}")


if __name__ == "__main__":
    unittest.main()
