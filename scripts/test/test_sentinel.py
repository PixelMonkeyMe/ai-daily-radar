#!/usr/bin/env python3
"""日报哨兵的判断逻辑（纯函数，不联网）。

它要回答的问题只有一个：今天的日报到底有没有生成。
依据只有 data/reports/<今天>.json —— 不引入额外状态文件。
"""
import json
import os
import subprocess
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import sentinel_check as S  # noqa: E402


def run(date, status="completed", conclusion="success"):
    return {"date": date, "status": status, "conclusion": conclusion}


class TestDecide(unittest.TestCase):
    def test_report_exists_is_silent(self):
        action, _ = S.decide("2026-12-01", True, [], False)
        self.assertEqual(action, "skip_ok")

    def test_running_today_is_silent(self):
        action, _ = S.decide("2026-12-01", False,
                             [run("2026-12-01", "in_progress", "")], False)
        self.assertEqual(action, "skip_running")

    def test_duplicate_issue_is_silent(self):
        action, _ = S.decide("2026-12-01", False, [], True)
        self.assertEqual(action, "skip_dup")

    def test_no_runs_triggers(self):
        action, reason = S.decide("2026-12-01", False, [], False)
        self.assertEqual(action, "trigger")
        self.assertIn("没有任何", reason)

    def test_failed_run_opens_issue_without_retry(self):
        action, reason = S.decide("2026-12-01", False,
                                  [run("2026-12-01", "completed", "failure")], False)
        self.assertEqual(action, "issue_no_retry")
        self.assertIn("失败", reason)

    def test_success_run_without_report_opens_issue(self):
        # 跑成功了却没文件：可能没提交，也得报，但不能重跑
        action, _ = S.decide("2026-12-01", False,
                             [run("2026-12-01", "completed", "success")], False)
        self.assertEqual(action, "issue_no_retry")

    def test_yesterday_runs_do_not_count(self):
        action, _ = S.decide("2026-12-01", False,
                             [run("2026-11-30", "completed", "failure")], False)
        self.assertEqual(action, "trigger")


class TestTimezone(unittest.TestCase):
    def test_utc_to_beijing_crosses_midnight(self):
        # UTC 11-30 23:30 = 北京 12-01 07:30
        self.assertEqual(S.local_date("2026-11-30T23:30:00Z"), "2026-12-01")

    def test_morning_utc_stays_same_day(self):
        # UTC 12-01 00:10 = 北京 12-01 08:10
        self.assertEqual(S.local_date("2026-12-01T00:10:00Z"), "2026-12-01")

    def test_garbage_is_empty(self):
        self.assertEqual(S.local_date("not-a-date"), "")


class TestCli(unittest.TestCase):
    """命令行入口：workflow 就是用这种方式调它的"""

    def _call(self, *args):
        script = os.path.join(os.path.dirname(SCRIPT_DIR), "sentinel_check.py")
        out = subprocess.run([sys.executable, script, *args],
                             capture_output=True, text=True)
        return out.stdout

    def test_prints_action(self):
        out = self._call("--date", "2026-12-01", "--report-exists", "false")
        self.assertIn("ACTION=trigger", out)

    def test_bad_runs_json_does_not_crash(self):
        out = self._call("--date", "2026-12-01", "--report-exists", "false",
                         "--runs-json", "{not json")
        self.assertIn("ACTION=", out)

    def test_raw_gh_json_is_converted(self):
        raw = json.dumps([{"status": "in_progress", "conclusion": "",
                           "createdAt": "2026-11-30T23:30:00Z"}])
        out = self._call("--date", "2026-12-01", "--report-exists", "false",
                         "--runs-json", raw)
        self.assertIn("ACTION=skip_running", out)   # UTC 跨日也要算成今天


if __name__ == "__main__":
    unittest.main(verbosity=2)
