"""SQLite 持久化：URL/标题去重 + 历史查询 + 自动清理"""
import os
import sqlite3
from datetime import datetime, timezone, timedelta

BASE = os.path.join(os.path.dirname(__file__), "..")
DB_PATH = os.path.join(BASE, "data", "radar.db")

# Jaccard 相似度阈值（标题模糊匹配）
SIMILARITY_THRESHOLD = 0.6

# 已初始化过表结构的 DB 路径（绝对路径）集合
_INIT_PATHS = set()

# 历史日期内存索引：{"db_path": 绝对路径, "by_url": {url: (sorted_dates)}, "entries": [(frozenset(bigrams), (sorted_dates)), ...]}
_MEM_INDEX = {"db_path": None, "by_url": {}, "entries": []}


def _connect():
    path = os.path.abspath(DB_PATH)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    if path not in _INIT_PATHS:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS items (
                url TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                date TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                importance INTEGER DEFAULT 3,
                history_dates TEXT DEFAULT ''
            )
        """)
        # 兼容旧表：添加 history_dates 列（如果不存在）
        try:
            conn.execute("ALTER TABLE items ADD COLUMN history_dates TEXT DEFAULT ''")
        except Exception:
            pass  # 列已存在
        conn.execute("CREATE INDEX IF NOT EXISTS idx_title ON items(title)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_date ON items(date)")
        conn.commit()
        _INIT_PATHS.add(path)
    return conn


def _bigrams(text):
    """返回文本小写形式的字符 bigram 集合"""
    t = (text or "").lower()
    if len(t) < 2:
        return frozenset()
    return frozenset(t[i:i + 2] for i in range(len(t) - 1))


def _invalidate_cache():
    """清空历史日期内存索引"""
    _MEM_INDEX["db_path"] = None
    _MEM_INDEX["by_url"] = {}
    _MEM_INDEX["entries"] = []


def _parse_dates(history_dates):
    return tuple(sorted(d.strip() for d in history_dates.split(",") if d.strip()))


def _ensure_mem_index():
    """确保内存索引与当前 DB_PATH 一致，不一致时从 SQLite 构建"""
    path = os.path.abspath(DB_PATH)
    if _MEM_INDEX["db_path"] == path:
        return
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT url, title, history_dates FROM items WHERE history_dates != ''"
        ).fetchall()
    finally:
        conn.close()
    by_url = {}
    entries = []
    for r in rows:
        dates = _parse_dates(r["history_dates"] or "")
        by_url[r["url"]] = dates
        bg = _bigrams(r["title"])
        if len(bg) > 0:
            entries.append((bg, dates))
    _MEM_INDEX["db_path"] = path
    _MEM_INDEX["by_url"] = by_url
    _MEM_INDEX["entries"] = entries


def insert_items(items, date_str, importance_map=None):
    """
    将 items 列表写入 SQLite。已存在的 URL 更新 last_seen 并追加日期到 history_dates；
    importance_map: {url: int} 可选，AI 解读后的 importance 分数
    """
    importance_map = importance_map or {}
    conn = _connect()
    inserted = 0
    updated = 0
    for item in items:
        url = item.get("url", "")
        if not url:
            continue
        title = (item.get("title") or "").strip()
        source = item.get("source", "")
        imp = importance_map.get(url, item.get("importance", 3))
        try:
            conn.execute(
                "INSERT INTO items (url, title, source, date, first_seen, last_seen, importance, history_dates) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (url, title or url, source, date_str, date_str, date_str, imp, date_str)
            )
            inserted += 1
        except sqlite3.IntegrityError:
            # 已存在：追加日期到 history_dates，更新 last_seen 和 importance
            row = conn.execute(
                "SELECT date, title, importance, history_dates FROM items WHERE url=?", (url,)
            ).fetchone()
            if row is None:
                raise
            dates = sorted({row["date"], date_str} | {
                d.strip() for d in (row["history_dates"] or "").split(",") if d.strip()
            })
            latest = date_str == dates[-1]
            conn.execute(
                "UPDATE items SET date=?, first_seen=?, last_seen=?, title=?, importance=?, "
                "history_dates=? WHERE url=?",
                (dates[0], dates[0], dates[-1],
                 (title if latest else row["title"]) or row["title"] or title or url,
                 imp if latest else row["importance"], ",".join(dates), url)
            )
            updated += 1
    conn.commit()
    conn.close()
    _invalidate_cache()
    return inserted, updated


def find_previous_dates(url, title, current_date, limit=3):
    """
    查找该条目在哪些历史日期出现过。
    精确匹配 URL 的 history_dates 字段，或标题 Jaccard >= 0.6 的 history_dates。
    返回去重后的日期列表（降序，排除 current_date，最多 limit 个）。
    """
    _ensure_mem_index()
    dates = set()

    # 精确匹配 URL
    for d in _MEM_INDEX["by_url"].get(url, ()):
        if d and d < current_date:
            dates.add(d)

    if len(dates) < limit:
        # 模糊匹配标题：遍历内存 bigram 索引
        target = _bigrams(title)
        if target:
            for bg, history in _MEM_INDEX["entries"]:
                union = len(target | bg)
                if union and len(target & bg) / union >= SIMILARITY_THRESHOLD:
                    for d in history:
                        if d and d < current_date:
                            dates.add(d)

    return sorted(dates, reverse=True)[:limit]


def get_top_historical(min_date, limit=20, min_importance=4):
    """获取历史中 importance >= min_importance 的高分条目（用于 Top 5 补全）"""
    conn = _connect()
    rows = conn.execute(
        "SELECT url, title, source, last_seen AS date, importance FROM items "
        "WHERE last_seen >= ? AND importance >= ? "
        "ORDER BY importance DESC, last_seen DESC LIMIT ?",
        (min_date, min_importance, limit)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def cleanup_old(days=90):
    """清理 N 天前的数据"""
    cutoff = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=days)).strftime("%Y-%m-%d")
    conn = _connect()
    last_report_date = "COALESCE(NULLIF(substr(history_dates, -10), ''), date)"
    # 保留已不在日报 JSON 中的历史记录，并修正旧版写入的运行时间。
    conn.execute(
        f"UPDATE items SET first_seen=date, last_seen={last_report_date} "
        f"WHERE first_seen != date OR last_seen != {last_report_date}"
    )
    cur = conn.execute("DELETE FROM items WHERE last_seen < ?", (cutoff,))
    conn.commit()
    deleted = cur.rowcount
    conn.close()
    _invalidate_cache()
    if deleted:
        print(f"SQLite cleanup: 删除 {deleted} 条 {days} 天前的记录")
    return deleted


def _jaccard(a, b):
    """基于字符 bigram 的 Jaccard 相似度"""
    if len(a) < 2 or len(b) < 2:
        return 0.0
    sa = set(a[i:i + 2] for i in range(len(a) - 1))
    sb = set(b[i:i + 2] for i in range(len(b) - 1))
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


def stats():
    """返回数据库统计信息"""
    conn = _connect()
    total = conn.execute("SELECT COUNT(*) as c FROM items").fetchone()["c"]
    sources = conn.execute("SELECT source, COUNT(*) as c FROM items GROUP BY source ORDER BY c DESC").fetchall()
    conn.close()
    return {"total": total, "sources": {r["source"]: r["c"] for r in sources}}
