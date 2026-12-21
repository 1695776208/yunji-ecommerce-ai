"""孤儿向量的识别与清理。

场景：素材在界面上删掉了，向量却还留在库里（历史版本删除时向量库没响应，错误被吞）。
这种向量检索得到、界面上却看不到，也没有任何入口能删——只能靠比对来清。
"""
import unittest
from unittest.mock import MagicMock, patch

from app.services import vectorstore


class _FakeIterator:
    def __init__(self, batches):
        self._batches = list(batches)

    def next(self):
        return self._batches.pop(0) if self._batches else []

    def close(self):
        pass


def _fake_client(asset_ids, batch=2):
    fake = MagicMock()
    rows = [{"asset_id": a} for a in asset_ids]
    batches = [rows[i : i + batch] for i in range(0, len(rows), batch)]
    fake.query_iterator.return_value = _FakeIterator(batches)
    return fake


class OrphanDetection(unittest.TestCase):
    def test_finds_vectors_whose_asset_is_gone(self):
        fake = _fake_client(["k-a", "k-gone", "k-b", "k-a"])  # 重复 asset_id 只算一条
        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            orphans = vectorstore.find_orphans({"k-a", "k-b"})
        self.assertEqual(orphans, ["k-gone"])

    def test_returns_empty_when_all_alive(self):
        fake = _fake_client(["k-a", "k-b"])
        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            self.assertEqual(vectorstore.find_orphans({"k-a", "k-b"}), [])

    def test_empty_vector_store_is_not_an_error(self):
        fake = _fake_client([])
        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            self.assertEqual(vectorstore.find_orphans({"k-a"}), [])


class OrphanCleanup(unittest.TestCase):
    def test_deletes_only_orphans(self):
        fake = _fake_client(["k-a", "k-gone", "k-lost"])
        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            removed = vectorstore.delete_orphans({"k-a"})

        self.assertEqual(removed, 2)
        flt = fake.delete.call_args.kwargs["filter"]
        self.assertIn('"k-gone"', flt)
        self.assertIn('"k-lost"', flt)
        self.assertNotIn('"k-a"', flt, "正常素材不能被误删")

    def test_no_delete_call_when_nothing_to_clean(self):
        fake = _fake_client(["k-a"])
        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            removed = vectorstore.delete_orphans({"k-a"})

        self.assertEqual(removed, 0)
        fake.delete.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class DeleteRefusesWhenVectorStoreDown(unittest.TestCase):
    """向量删不掉时，素材记录必须保留。

    旧实现把异常吞掉继续删记录，于是向量成了永久残留——界面上看不到、
    也没有入口能清，只能靠上面的比对工具回收。宁可让用户重试也不产生脏数据。
    """

    def test_delete_aborts_and_keeps_record(self):
        from app.api import knowledge as knowledge_api
        from app.api.core import ApiError

        class _FakeDB:
            def __init__(self):
                self.deleted = False
                self.asset = object()

            def get(self, model, key):
                return self.asset

            def delete(self, obj):
                self.deleted = True

            def commit(self):
                pass

        db = _FakeDB()
        with patch.object(knowledge_api.rag.vectorstore, "delete_by_asset",
                          side_effect=RuntimeError("milvus timeout")):
            with self.assertRaises(ApiError) as ctx:
                knowledge_api.delete_asset("k-any", request=None, db=db)

        self.assertEqual(ctx.exception.code, 50310)
        self.assertFalse(db.deleted, "向量没删掉就不能删素材记录，否则会留下无法清理的残留向量")


if __name__ == "__main__":
    unittest.main()
