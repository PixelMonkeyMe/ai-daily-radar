#!/usr/bin/env python3
"""backfill_ai_analysis 的增量短路与更新主键选择测试。"""
import importlib.util
import os
import sys
import unittest
from unittest import mock

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPTS_DIR)

import backfill_ai_analysis as B  # noqa: E402


class FakeResponse:
    def __init__(self, data):
        self.data = data


class FakeTable:
    def __init__(self, favorites, updates):
        self._favorites = favorites
        self._updates = updates
        self._select_data = None
        self._update_data = None
        self._eq = None

    def select(self, *args, **kwargs):
        self._select_data = self._favorites
        return self

    def update(self, data):
        self._update_data = data
        return self

    def eq(self, col, val):
        self._eq = (col, val)
        return self

    def execute(self):
        if self._update_data is not None:
            self._updates.append({"data": self._update_data, "eq": self._eq})
            return FakeResponse([])
        return FakeResponse(self._select_data)


class FakeClient:
    def __init__(self, favorites):
        self.favorites = favorites
        self.updates = []

    def table(self, name):
        assert name == "favorites"
        return FakeTable(self.favorites, self.updates)


REPORT_ITEM = {
    "what": "这是摘要",
    "industry_use": "这是用途",
    "capability": "能力",
    "assessment": "评估",
    "risk": "风险",
    "importance": 4,
    "date": "2027-01-01",
}


class TestBackfillShortCircuit(unittest.TestCase):
    def test_skips_load_all_reports_when_no_pending(self):
        favorites = [
            {"id": 1, "url": "https://a.example", "title": "有 what", "what": "已有"},
            {"id": 2, "url": "https://b.example", "title": "有 industry_use", "industry_use": "已有"},
        ]
        client = FakeClient(favorites)
        with mock.patch.object(B, "load_all_reports") as loader:
            B.backfill_favorites(sb=client)

        loader.assert_not_called()
        self.assertEqual(client.updates, [])

    def test_pending_with_id_updates_by_id(self):
        favorites = [
            {"id": 42, "url": "https://a.example", "title": "待回填"},
        ]
        client = FakeClient(favorites)
        with mock.patch.object(B, "load_all_reports", return_value={"https://a.example": REPORT_ITEM}):
            B.backfill_favorites(sb=client)

        self.assertEqual(len(client.updates), 1)
        self.assertEqual(client.updates[0]["eq"], ("id", 42))
        self.assertEqual(client.updates[0]["data"]["what"], REPORT_ITEM["what"])

    def test_pending_without_id_falls_back_to_url(self):
        favorites = [
            {"url": "https://a.example", "title": "无 id"},
        ]
        client = FakeClient(favorites)
        with mock.patch.object(B, "load_all_reports", return_value={"https://a.example": REPORT_ITEM}):
            B.backfill_favorites(sb=client)

        self.assertEqual(len(client.updates), 1)
        self.assertEqual(client.updates[0]["eq"], ("url", "https://a.example"))


class TestLazyClient(unittest.TestCase):
    def test_get_client_requires_service_key(self):
        env = {k: v for k, v in os.environ.items() if k != "SUPABASE_SERVICE_KEY"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError):
                B.get_client()

    def test_module_importable_without_service_key(self):
        path = os.path.join(SCRIPTS_DIR, "backfill_ai_analysis.py")
        env = {k: v for k, v in os.environ.items() if k != "SUPABASE_SERVICE_KEY"}
        with mock.patch.dict(os.environ, env, clear=True):
            spec = importlib.util.spec_from_file_location("_backfill_no_key", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.assertTrue(module.SUPABASE_URL.startswith("http"))


if __name__ == "__main__":
    unittest.main()
