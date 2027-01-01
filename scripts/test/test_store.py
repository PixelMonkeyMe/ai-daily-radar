#!/usr/bin/env python3
"""data/store.py 单元测试：SQLite 持久化 + 内存相似度索引"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "data"))

import store  # noqa: E402


class TestStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db_path = store.DB_PATH
        self._old_init_paths = set(store._INIT_PATHS)
        store.DB_PATH = os.path.join(self._tmp.name, "radar.db")
        store._INIT_PATHS.clear()
        store._invalidate_cache()

    def tearDown(self):
        store.DB_PATH = self._old_db_path
        store._INIT_PATHS.clear()
        store._INIT_PATHS.update(self._old_init_paths)
        store._invalidate_cache()
        self._tmp.cleanup()

    def test_insert_items_and_append_history_dates(self):
        inserted, updated = store.insert_items(
            [
                {"url": "https://example.com/a", "title": "AI 新闻 A", "source": "test"},
                {"url": "https://example.com/b", "title": "AI 新闻 B", "source": "test"},
            ],
            "2026-01-01",
        )
        self.assertEqual((inserted, updated), (2, 0))

        inserted, updated = store.insert_items(
            [{"url": "https://example.com/a", "title": "AI 新闻 A", "source": "test"}],
            "2026-01-02",
        )
        self.assertEqual((inserted, updated), (0, 1))

        conn = store._connect()
        row = conn.execute(
            "SELECT history_dates FROM items WHERE url=?", ("https://example.com/a",)
        ).fetchone()
        conn.close()
        self.assertEqual(row["history_dates"], "2026-01-01,2026-01-02")

    def test_find_previous_dates_exact_url_excludes_current(self):
        store.insert_items(
            [{"url": "https://example.com/a", "title": "AI 新闻 A", "source": "test"}],
            "2026-01-01",
        )
        store.insert_items(
            [{"url": "https://example.com/a", "title": "AI 新闻 A", "source": "test"}],
            "2026-01-02",
        )
        got = store.find_previous_dates("https://example.com/a", "AI 新闻 A", "2026-01-02")
        self.assertEqual(got, ["2026-01-01"])

    def test_find_previous_dates_fuzzy_title_match(self):
        store.insert_items(
            [{"url": "https://example.com/orig",
              "title": "DeepSeek 发布 V4 推理模型", "source": "test"}],
            "2026-01-01",
        )
        got = store.find_previous_dates(
            "https://example.com/other",
            "DeepSeek 发布 V4 推理模型（更新）",
            "2026-01-03",
        )
        self.assertEqual(got, ["2026-01-01"])

    def test_mem_index_invalidated_after_new_insert(self):
        store.insert_items(
            [{"url": "https://example.com/a", "title": "AI 新闻 A", "source": "test"}],
            "2026-01-01",
        )
        self.assertEqual(
            store.find_previous_dates("https://example.com/a", "AI 新闻 A", "2026-02-01"),
            ["2026-01-01"],
        )
        # 索引已缓存后插入新日期，应立即能查到
        store.insert_items(
            [{"url": "https://example.com/a", "title": "AI 新闻 A", "source": "test"}],
            "2026-01-15",
        )
        self.assertEqual(
            store.find_previous_dates("https://example.com/a", "AI 新闻 A", "2026-02-01"),
            ["2026-01-15", "2026-01-01"],
        )

    def test_get_top_historical_sorted_by_importance(self):
        store.insert_items(
            [
                {"url": "https://example.com/1", "title": "低分", "source": "s", "importance": 4},
                {"url": "https://example.com/2", "title": "高分", "source": "s", "importance": 5},
                {"url": "https://example.com/3", "title": "更低分", "source": "s", "importance": 3},
            ],
            "2026-01-10",
        )
        rows = store.get_top_historical("2026-01-01", limit=10, min_importance=4)
        self.assertEqual([r["url"] for r in rows],
                         ["https://example.com/2", "https://example.com/1"])
        self.assertEqual([r["importance"] for r in rows], [5, 4])


if __name__ == "__main__":
    unittest.main()
