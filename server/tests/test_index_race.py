"""索引任务与「删除素材」并发时的行为。

场景：用户在页面上点「入库」，后台索引还没跑完，他立刻点了「删除」。
旧实现会抛 ObjectDeletedError，一屏堆栈，而且可能把向量写进库里变成孤儿。
正确行为：任务安静作废，不抛异常，不留下向量。
"""
import unittest
from unittest.mock import patch

from app.db import SessionLocal
from app.models import KnowledgeAsset
from app.services import rag


def _new_asset(db, asset_id: str, content: str) -> KnowledgeAsset:
    a = KnowledgeAsset(
        id=asset_id,
        title="并发测试素材",
        platform="小红书",
        format="图文笔记",
        industry="",
        content=content,
        tags="[]",
        status="未索引",
    )
    db.add(a)
    db.commit()
    return a


class IndexAfterDelete(unittest.TestCase):
    def setUp(self):
        self.aid = "k-test-race-001"
        db = SessionLocal()
        db.query(KnowledgeAsset).filter(KnowledgeAsset.id == self.aid).delete()
        db.commit()
        db.close()

    def tearDown(self):
        db = SessionLocal()
        db.query(KnowledgeAsset).filter(KnowledgeAsset.id == self.aid).delete()
        db.commit()
        db.close()

    def test_deleted_while_indexing_returns_zero_without_raising(self):
        db = SessionLocal()
        asset = _new_asset(db, self.aid, "露营椅承重看参数里的静态承重，实际使用要留三成余量。")

        # 模拟另一个会话（用户的删除请求）把素材删掉
        other = SessionLocal()
        other.query(KnowledgeAsset).filter(KnowledgeAsset.id == self.aid).delete()
        other.commit()
        other.close()

        with patch.object(rag.vectorstore, "delete_by_asset") as del_v, \
             patch.object(rag.vectorstore, "upsert") as up_v:
            n = rag.index_asset(db, asset)

        db.close()
        self.assertEqual(n, 0, "素材已删除，索引应作废并返回 0")
        self.assertFalse(up_v.called, "素材已删除时不应该写入任何向量（会变成孤儿）")
        del_v.assert_called()

    def test_missing_asset_does_not_touch_vector_store(self):
        """素材在向量化期间被删：写入前必须再查一次存在性。"""
        db = SessionLocal()
        asset = _new_asset(db, self.aid, "短内容也要能走完流程，这里放一句足够长的正文用于切分。")

        # 让「写入前存在性检查」返回空，模拟向量化期间被删
        with patch.object(rag.vectorstore, "delete_by_asset"), \
             patch.object(rag.vectorstore, "upsert") as up_v, \
             patch.object(rag.embedding, "encode", return_value=[[0.1] * 8]) as enc:
            real_execute = db.execute

            def fake_execute(stmt, *a, **kw):
                s = str(stmt)
                if "knowledge_assets" in s and s.strip().upper().startswith("SELECT"):
                    class _Empty:
                        def first(self_inner):
                            return None
                    # 第一次（开头的状态 UPDATE 不受影响），这里只拦截 SELECT
                    return _Empty()
                return real_execute(stmt, *a, **kw)

            db.execute = fake_execute
            try:
                n = rag.index_asset(db, asset)
            finally:
                del db.execute

        db.close()
        self.assertEqual(n, 0)
        self.assertFalse(up_v.called)


if __name__ == "__main__":
    unittest.main()
