"""向量库不可用时的降级回归测试。

真实故障：Docker 没启动 → Milvus 不在 → 知识库、AI 客服、内容生成整片 500。
Milvus 是外部依赖，它不在不应该让页面报 500，而应该：
1. 检索降级为空结果，同时把错误原文留在 `vectorstore.last_error`；
2. 客服据此回答「知识库连不上」，而不是「知识库里没有」（后者会让人白补素材）；
3. 知识库统计降级为 0 + degraded 标记，页面仍能打开。

这里用 mock 让向量库抛错，不需要真的停容器。

运行：
    cd server && python -m unittest tests.test_rag_degrade -v
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.services import rag, vectorstore


class RagDegradeTests(unittest.TestCase):
    def setUp(self):
        vectorstore.last_error = ""
        self._enc = patch.object(rag.embedding, "encode_one", return_value=[0.1, 0.2])
        self._enc.start()
        self.addCleanup(self._enc.stop)
        self._reset = patch.object(vectorstore, "reset", lambda: None)
        self._reset.start()
        self.addCleanup(self._reset.stop)

    def test_search_degrades_to_empty_on_vector_error(self):
        boom = RuntimeError("Fail connecting to server on 127.0.0.1:19530")
        with patch.object(vectorstore, "search", side_effect=boom):
            hits = rag.search(None, "第一次去露营要准备什么")
        self.assertEqual(hits, [], "向量库故障时必须降级为空结果，不能抛出给接口层")
        self.assertIn("19530", vectorstore.last_error, "必须留下错误原文供接口层区分语义")

    def test_search_clears_error_after_recovery(self):
        with patch.object(vectorstore, "search", side_effect=RuntimeError("down")):
            rag.search(None, "露营椅承重")
        self.assertNotEqual(vectorstore.last_error, "")

        with patch.object(vectorstore, "search", return_value=[]):
            rag.search(None, "露营椅承重")
        self.assertEqual(vectorstore.last_error, "", "恢复后必须清掉旧错误，否则会一直报不可用")

    def test_stats_degrades_instead_of_raising(self):
        with patch.object(vectorstore, "available", return_value=(False, "Fail connecting")):
            out = rag.stats()
        self.assertTrue(out["degraded"])
        self.assertEqual(out["vector_count"], 0)
        self.assertIn("Fail connecting", out["error"])

    def test_stats_healthy(self):
        with patch.object(vectorstore, "available", return_value=(True, "")), patch.object(
            vectorstore, "count", return_value=27
        ):
            out = rag.stats()
        self.assertFalse(out["degraded"])
        self.assertEqual(out["vector_count"], 27)


class ClientResetTests(unittest.TestCase):
    def test_reset_drops_cached_client(self):
        """容器重启后旧连接会一直失败，reset 必须能把缓存清掉。"""
        fake = type("C", (), {"close": lambda self: None})()
        vectorstore._client = fake
        vectorstore.reset()
        self.assertIsNone(vectorstore._client)


if __name__ == "__main__":
    unittest.main(verbosity=2)
