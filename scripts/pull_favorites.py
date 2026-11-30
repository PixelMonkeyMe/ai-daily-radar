#!/usr/bin/env python3
"""从 Supabase 拉收藏清单，供审计使用（需要 SUPABASE_SERVICE_KEY）。"""
import json
import os
import urllib.request

KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
BASE = "https://bvhzexdluniqdwmsxaxw.supabase.co/rest/v1/favorites"
out = []

if not KEY:
    print("缺少 SUPABASE_SERVICE_KEY")
else:
    req = urllib.request.Request(
        BASE + "?select=url,title,context_note&limit=2000",
        headers={"apikey": KEY, "Authorization": "Bearer " + KEY})
    rows = json.load(urllib.request.urlopen(req, timeout=30))
    out = [{"url": r["url"], "title": r.get("title", ""),
            "has_note": bool((r.get("context_note") or "").strip())}
           for r in rows if r.get("url")]

json.dump(out, open("/tmp/urls.json", "w"), ensure_ascii=False)
print("收藏 %d 条，其中有备注 %d 条" % (len(out), sum(1 for x in out if x["has_note"])))
