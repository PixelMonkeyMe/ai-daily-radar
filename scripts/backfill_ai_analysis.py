#!/usr/bin/env python3
"""
Phase 3.3c: 回填现有收藏的 AI 分析数据
从 data/reports/*.json 中读取完整 AI 分析，更新到 favorites 表
"""

import json
import os
from pathlib import Path

# Supabase 配置
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://bvhzexdluniqdwmsxaxw.supabase.co").strip()


def get_client():
    """懒初始化 Supabase 客户端；缺少 service key 时抛出 RuntimeError"""
    key = (os.environ.get("SUPABASE_SERVICE_KEY") or "").strip()
    if not key:
        raise RuntimeError("请设置环境变量 SUPABASE_SERVICE_KEY")
    from supabase import create_client
    return create_client(SUPABASE_URL, key)


def load_all_reports():
    """加载所有日报 JSON 文件，建立 URL -> item 的映射"""
    url_map = {}
    reports_dir = Path("data/reports")

    if not reports_dir.exists():
        print(f"❌ 错误：{reports_dir} 目录不存在")
        return url_map

    for json_file in reports_dir.glob("*.json"):
        try:
            with open(json_file, 'r', encoding='utf-8') as f:
                report = json.load(f)
                date = report.get("date", "")
                items = report.get("items", [])

                for item in items:
                    url = item.get("url", "")
                    if url:
                        url_map[url] = {
                            "what": item.get("what", ""),
                            "industry_use": item.get("industry_use", ""),
                            "capability": item.get("capability", ""),
                            "assessment": item.get("assessment", ""),
                            "risk": item.get("risk", ""),
                            "importance": item.get("importance", 3),
                            "date": date
                        }
        except Exception as e:
            print(f"⚠️ 读取 {json_file} 失败：{e}")

    return url_map


def backfill_favorites(sb=None):
    """回填收藏的 AI 分析数据"""
    if sb is None:
        sb = get_client()

    print("\n📖 读取收藏夹数据...")
    response = sb.table("favorites").select("*").execute()
    favorites = response.data

    if not favorites:
        print("✅ 收藏夹为空，无需回填")
        return

    print(f"✅ 读取了 {len(favorites)} 条收藏")

    # 只处理尚无 AI 分析数据的记录；全部已有时短路，不扫描历史日报
    pending = [
        fav for fav in favorites
        if not (fav.get("what") or fav.get("industry_use"))
    ]
    if not pending:
        print("✅ 所有收藏均已有 AI 分析数据，无需回填")
        return

    skipped = len(favorites) - len(pending)

    print("📖 加载日报数据...")
    url_map = load_all_reports()
    print(f"✅ 加载了 {len(url_map)} 条日报数据")

    # 统计
    total = len(favorites)
    updated = 0
    not_found = 0

    print("\n🔄 开始回填...")
    for fav in pending:
        url = fav.get("url", "")

        # 查找对应的日报数据
        if url not in url_map:
            print(f"  ⚠️ 未找到：{fav.get('title', '')[:30]}...")
            not_found += 1
            continue

        # 更新
        item_data = url_map[url]
        update_data = {
            "what": item_data["what"],
            "industry_use": item_data["industry_use"],
            "capability": item_data["capability"],
            "assessment": item_data["assessment"],
            "risk": item_data["risk"],
            "importance": item_data["importance"]
        }

        try:
            query = sb.table("favorites").update(update_data)
            if fav.get("id"):
                query = query.eq("id", fav["id"])
            else:
                query = query.eq("url", url)
            query.execute()
            updated += 1
            print(f"  ✅ 更新：{fav.get('title', '')[:30]}...")
        except Exception as e:
            print(f"  ❌ 失败：{fav.get('title', '')[:30]}... - {e}")

    print(f"\n{'='*60}")
    print(f"📊 回填完成：")
    print(f"  - 总计：{total} 条")
    print(f"  - 已更新：{updated} 条")
    print(f"  - 已跳过（有数据）：{skipped} 条")
    print(f"  - 未找到：{not_found} 条")
    print(f"{'='*60}")


if __name__ == "__main__":
    print("="*60)
    print("Phase 3.3c: 回填收藏的 AI 分析数据")
    print("="*60)
    try:
        backfill_favorites()
    except RuntimeError as e:
        print(f"❌ 错误：{e}")
        exit(1)
