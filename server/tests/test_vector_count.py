"""知识库「向量数」口径。

Milvus 删除只写墓碑，`get_collection_stats().row_count` 是物理行数，
删掉素材后不会下降。用它当「知识库有多少向量」会虚高，
用户删了素材却看到数字涨了，会以为删除没生效或者索引在重复堆积。
这里锁定：对外计数必须是**可见行**，聚合查询不可用时才回落物理行数。
"""
import unittest
from unittest.mock import MagicMock, patch

from app.services import vectorstore


class VectorCountSemantics(unittest.TestCase):
    def test_uses_aggregate_visible_count(self):
        fake = MagicMock()
        fake.query.return_value = [{"count(*)": 12}]
        fake.get_collection_stats.return_value = {"row_count": 31}  # 含 19 行墓碑

        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            self.assertEqual(vectorstore.count(), 12, "对外计数应为可见行，不是物理行数")

        fake.get_collection_stats.assert_not_called()

    def test_falls_back_when_aggregate_unsupported(self):
        """老版本 Milvus 不支持 count(*)：不能直接报 0，要退回物理行数。"""
        fake = MagicMock()
        fake.query.side_effect = RuntimeError("unsupported aggregation")
        fake.get_collection_stats.return_value = {"row_count": 7}

        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            self.assertEqual(vectorstore.count(), 7)

    def test_returns_zero_when_everything_fails(self):
        fake = MagicMock()
        fake.query.side_effect = RuntimeError("down")
        fake.get_collection_stats.side_effect = RuntimeError("down")

        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            self.assertEqual(vectorstore.count(), 0, "向量库彻底不可用时应返回 0 而非抛错")

    def test_stored_count_reports_physical_rows(self):
        """诊断口径保留物理行数，用来解释「删了为什么还占空间」。"""
        fake = MagicMock()
        fake.get_collection_stats.return_value = {"row_count": 31}

        with patch.object(vectorstore, "ensure_collection"), \
             patch.object(vectorstore, "client", return_value=fake):
            self.assertEqual(vectorstore.stored_count(), 31)


if __name__ == "__main__":
    unittest.main()
