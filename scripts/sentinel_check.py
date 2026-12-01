#!/usr/bin/env python3
"""日报哨兵：判断「今天的日报到底有没有生成」，只做判断，不做事。

判断依据只有一处：data/reports/<今天>.json 是否存在（不引入额外状态文件）。
把决策抽成纯函数，好在离线测每个分支；workflow 只负责收集事实 + 执行动作。
"""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone

RUNNING = {"in_progress", "queued", "waiting", "requested", "pending"}
TZ = timezone(timedelta(hours=8))      # Asia/Shanghai，无夏令时；与报告 fetched_at 对齐


def local_date(iso_utc):
    """把 GitHub 的 createdAt（UTC）换成北京日期"""
    try:
        return datetime.fromisoformat((iso_utc or "")[:19]).replace(
            tzinfo=timezone.utc).astimezone(TZ).strftime("%Y-%m-%d")
    except Exception:
        return ""


def decide(date, report_exists, runs, issue_exists):
    """返回 (action, reason)。

    action:
      skip_ok        报告已存在
      skip_running   今天的 daily 还在跑
      skip_dup       今天已经开过哨兵 Issue（一天最多一次）
      issue_no_retry 今天跑过但失败了 / 跑成功却没有报告 —— 开 Issue，不重跑
      trigger        今天完全没跑过 —— 触发 daily + 开 Issue
    """
    if report_exists:
        return "skip_ok", "data/reports/%s.json 已存在" % date
    if issue_exists:
        return "skip_dup", "今天已开过哨兵 Issue，不再重复触发"
    todays = [r for r in (runs or []) if (r.get("date") or "") == date]
    if any((r.get("status") or "") in RUNNING for r in todays):
        return "skip_running", "今天的 daily 正在运行中"
    if todays:
        conclusions = [(r.get("conclusion") or "unknown") for r in todays]
        if any(c == "success" for c in conclusions):
            return "issue_no_retry", (
                "今天有成功的 daily 运行，但报告文件缺失（可能未提交）")
        return "issue_no_retry", "今天的 daily 运行失败：%s" % ",".join(conclusions)
    return "trigger", "今天没有任何 daily 运行记录，报告也不存在"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--report-exists", default="false")
    ap.add_argument("--runs-json", default="[]")
    ap.add_argument("--runs-file", default="")
    ap.add_argument("--issue-exists", default="false")
    args = ap.parse_args()

    raw = args.runs_json
    if args.runs_file:
        try:
            with open(args.runs_file, encoding="utf-8") as f:
                raw = f.read()
        except OSError:
            raw = "[]"
    try:
        raw_runs = json.loads(raw or "[]")
    except json.JSONDecodeError:
        raw_runs = []       # 事实读不到时按「没有运行」处理
    if not isinstance(raw_runs, list):
        raw_runs = []
    runs = []
    for r in raw_runs:
        if not isinstance(r, dict):
            continue
        d = r.get("date") or local_date(r.get("createdAt"))
        runs.append({"date": d, "status": r.get("status") or "",
                     "conclusion": r.get("conclusion") or ""})

    action, reason = decide(args.date, args.report_exists == "true", runs,
                            args.issue_exists == "true")
    print("ACTION=%s" % action)
    print("REASON=%s" % reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
