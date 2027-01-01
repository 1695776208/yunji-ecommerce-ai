"""云库存优选本地 INT8 ONNX 混合意图路由器测试（向后兼容 + 降级 + 延迟）。"""
from __future__ import annotations

import time
import unittest
from pathlib import Path

from app.services import intent, onnx_router, ops_intent


class TestOnnxHybridRouter(unittest.TestCase):
    def test_l0_rules_remain_fast_and_exact(self):
        c = intent.detect_hybrid("你好")
        self.assertEqual(c["intent"], "social")
        self.assertEqual(c["source"], "l0_rule")

        o = ops_intent.detect_hybrid("转人工")
        self.assertEqual(o["intent"], "unsupported")
        self.assertEqual(o["source"], "l0_rule")

    def test_missing_model_graceful_fallback(self):
        clf = onnx_router.OnnxTextClassifier(Path("/nonexistent/router_dir"), "missing_test")
        self.assertFalse(clf.load())
        self.assertIsNone(clf.predict("测试一下"))

    def test_customer_and_ops_onnx_loaded(self):
        cr = onnx_router.get_customer_router()
        orr = onnx_router.get_ops_router()
        if cr.is_ready:
            cr.predict("露营椅还有货嘛")
            t0 = time.perf_counter()
            res = intent.detect_hybrid("我不是要退货，就是想问问这个杯子装滚水烫不烫嘴")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIn(res["source"], ("l1_onnx", "l2_low_conf_rule", "l0_rule"))
            self.assertLess(elapsed_ms, 150.0)
            self.assertIn("intent", res)

            # 隐式改地址/取消信号
            act = intent.detect_hybrid("刚拍完发现收货人写错了，帮我换成新小区地址")
            self.assertIn(act["rawLabel"], ("order_action", "logistics", "aftersale"))

        if orr.is_ready:
            orr.predict("全店整体情况")
            t0 = time.perf_counter()
            res_ops = ops_intent.detect_hybrid("怕下周爆单掉链子，哪几个链接得赶紧叫工厂加急")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIn(res_ops["source"], ("l1_onnx", "l2_low_conf_rule", "l0_rule"))
            self.assertLess(elapsed_ms, 150.0)

    def test_ops_ask_sse_stream(self):
        """验证运营助手标准 SSE 流式端点 /api/ops/ask/stream 输出 router -> token -> done。"""
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from app.main import app

        with patch("app.services.llm.is_configured", return_value=False):
            client = TestClient(app)
            with client.stream("POST", "/api/ops/ask/stream", json={"question": "全店整体运营情况怎么样"}) as resp:
                self.assertEqual(resp.status_code, 200)
                self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
                body = "".join(resp.iter_text())
            self.assertIn("event: router", body)
            self.assertIn("event: cards", body)
            self.assertIn("event: token", body)
            self.assertIn("event: done", body)


if __name__ == "__main__":
    unittest.main()
