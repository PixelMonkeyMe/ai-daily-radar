"""抓取多个信息源，输出 data/raw.json

数据源：GitHub Trending / Rising、Hacker News (>=50pts)、HuggingFace、
        Product Hunt、Reddit r/MachineLearning (>=50ups)、量子位、36氪（48h 内）
"""
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 判定「依据薄」的规则与 summarize 同一份，避免各写一套漂移。
# 万一导入失败就退化为「不补正文」——补抓是增强，绝不能拖垮当天的日报。
try:
    from summarize import is_thin_evidence
except Exception:  # pragma: no cover
    def is_thin_evidence(desc):
        return False

try:
    from fetch_grounding import article_text, article_excerpt
except Exception:  # pragma: no cover
    def article_text(url, max_chars=500, timeout=8):
        return ""

    def article_excerpt(url, title="", max_chars=900, timeout=8):
        return ""

try:
    from fetch_grounding import _clean as clean_text
except Exception:  # pragma: no cover
    def clean_text(s):
        return re.sub(r"\s+", " ", s or "").strip()

BASE = os.path.join(os.path.dirname(__file__), "..")
HEADERS = {"User-Agent": "ai-daily-radar/1.0 (personal news bot)"}

# GitHub API 匿名只有 10 次/分钟，抓「新星项目」很容易被打穿（2026-12-12 就因此整栏 0 条）。
# 带上 token 后是 30 次/分钟；Actions 里由 daily.yml 注入 GITHUB_TOKEN。
GH_TOKEN = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()

# 已知抓不到的来源：Reddit 一律 403（见 fetch_reddit 注释），不算异常，不告警。
EXPECTED_EMPTY_SOURCES = {"Reddit ML"}
OUT = os.path.join(BASE, "data", "raw.json")

AI_KEYWORDS = re.compile(
    r"\bAI\b|\bLLM|GPT|Claude|Gemini|DeepSeek|Qwen|Kimi|agent|diffusion|transformer|"
    r"neural|machine learning|open.?source model|multimodal|RAG|inference", re.I)

CN_KEYWORDS = re.compile(r"AI|大模型|智能|GPT|模型|机器人|算法|自动驾驶|Agent", re.I)

# ─── 来源权重过滤 ─────────────────────────────────────────────
HN_MIN_POINTS = 50          # HN 低于 50 points 的不抓
REDDIT_MIN_UPVOTES = 50     # Reddit 低于 50 upvotes 的不抓
RSS_MAX_HOURS = 48          # RSS 只保留 48h 内的条目

# ─── RSS 正文补抓 ────────────────────────────────────────────
# 国内媒体的 RSS 摘要常常只有几个字（「沙利文报告」这种），下游会判成「依据薄」而
# 不给行业价值。正文其实抓得到，所以摘要薄时补一次正文当 description。
# 硬约束：失败/超时一律保留原摘要，绝不抛错，绝不影响当天日报。
DESC_MAX = 900              # 补抓后写回 description 的字数上限（不把全文塞进 prompt）
DESC_TIMEOUT = 8            # 单页抓取超时（秒）
DESC_BUDGET = 60            # 整批总预算（秒），超了就放弃剩下的
DESC_WORKERS = 4            # 并发上限
ENRICH_ENABLED = os.environ.get("ADR_ENRICH", "1") != "0"   # 出问题可 0 一秒关掉
# 只覆盖实测「有正文且抓得到」的来源。
# HF 走模型卡 README（见 hf_card_text），其余走文章页正文。
ENRICH_SOURCES = {"量子位", "36 氪", "Hacker News", "HuggingFace 热门模型"}

# ─── HuggingFace 模型卡 ─────────────────────────────────────
# 模型卡大量是伪内容：YAML frontmatter、license 声明、badge、模板句、纯链接。
# 宁可判不出来也不能把模板语当依据——剥完不足 30 字就照旧算薄。
HF_README = "https://huggingface.co/{id}/raw/main/README.md"
HF_API = "https://huggingface.co/api/models/{id}"
_FRONTMATTER = re.compile(r"\A﻿?\s*---\s*\n.*?\n---[ \t]*(\n|\Z)", re.S)
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_HTML_TAG = re.compile(r"<[^>]+>")
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s")
_MD_HR = re.compile(r"^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$")
_MD_TABLE = re.compile(r"^\s*\|")
_URL = re.compile(r"https?://\S+")
_MD_EMPHASIS = re.compile(r"\*\*|__|`{1,3}")
_LINK_BAR = re.compile(r"^\s*(?:[^|]{1,24}\s*\|\s*)+[^|]{1,24}\s*$")
# 模板 / 许可证 / 引用类套话
_HF_TEMPLATE = re.compile(
    r"this model card|model card for|this model was (?:trained|fine-?tuned|developed)|"
    r"the model was (?:trained|fine-?tuned)|we (?:train|trained|introduce|present)|"
    r"licensed under|license|apache-?2\.0|mit\b|llama2?\b.*license|"
    r"citation|bibtex|@article|citing this model|please cite|"
    r"for more (?:information|details)|"
    r"^(?:read our|see our|see an example|follow us|join our|get started|download the|"
    r"check out|visit our|try it)|"
    # 门禁模型的「同意访问」法律声明：实测 LTX 的卡正文全是这段
    r"agree and access|privacy policy|terms of use|contact details|request access|"
    r"hugging face will (?:share|process)|gated (?:repo|model)|"
    r"许可证|版权所有|引用本文", re.I)
# 卡片顶部常见链接词（通常和正文黏在一行），剥掉再判
_NAV_PREFIX = re.compile(
    r"^(?:(?:playground|tinker cookbook|discord|website|whitepaper|demo(?: & examples)?|"
    r"blog|github|docs?|paper|model card|hugging face|community|space)[\s|·:、,-]*)+",
    re.I)
_HF_META_KEYS = {
    "license", "license_name", "license_link", "base_model", "base_model_relation",
    "library_name", "tags", "datasets", "language", "pipeline_tag", "model_type",
    "inference", "widget", "thumbnail", "new_version", "paperswithcode_id",
    "model-index", "model_index", "arxiv",
}


def _hf_model_id(url):
    m = re.match(r"https?://huggingface\.co/([^/?#]+/[^/?#]+)", url or "")
    return m.group(1) if m else ""


def hf_card_clean(md, max_chars=DESC_MAX):
    """把模型卡 markdown 剥成实质文字。剥不干净就返回短文本（下游仍判薄）。"""
    t = _FRONTMATTER.sub("", md or "")
    # 行首导航条：| [Playground](a) | [Docs](b) 真描述…（在链接转换前整段剥掉）
    t = re.sub(r"^\s*(?:\[[^\]]*\]\([^)]*\)\s*\|\s*)+\[[^\]]*\]\([^)]*\)\s*",
               " ", t, flags=re.M)
    t = _MD_IMAGE.sub(" ", t)          # 先去掉 badge 图片
    t = _MD_LINK.sub(r"\1", t)         # 链接只留可见文字
    t = _HTML_TAG.sub(" ", t)
    t = html.unescape(t)
    lines = []
    for ln in t.splitlines():
        s = ln.strip()
        if not s or _MD_HR.match(s) or _MD_HEADING.match(s) or _MD_TABLE.match(s):
            continue
        if re.fullmatch(r"https?://\S+", s):
            continue                   # 整行就是一个链接 → 不是内容
        if _LINK_BAR.match(s):
            continue                   # 导航条：Playground | Demo | Discord
        lines.append(s)
    body = clean_text(" ".join(lines))
    body = _MD_EMPHASIS.sub("", body)
    body = clean_text(_URL.sub(" ", body))   # 句内残留链接也去掉
    # 导航条常和正文黏在一行：Playground | Demo | Discord 真正的描述…
    body = clean_text(re.sub(r"^(?:(?:[^|。.!?\n]{1,24})\s*\|\s*){1,4}", " ", body))
    body = clean_text(_NAV_PREFIX.sub("", body))
    # 句子级：模板/许可证/引用套话不要
    sents = re.split(r"(?<=[。！？!?])\s+|(?<=\.)\s+", body)
    kept = [s.strip() for s in sents
            if s.strip() and not _HF_TEMPLATE.search(s)
            and not re.fullmatch(r"[^\w一-鿿]+", s.strip())]
    out = clean_text(" ".join(kept))
    if len(out) > max_chars:                 # 尽量在词/句边界截断，别切半截词
        cut = out[:max_chars]
        for sep in ("。", ". ", "；", "，", " "):
            idx = cut.rfind(sep)
            if idx >= max_chars * 0.6:
                cut = cut[:idx + len(sep)]
                break
        out = cut
    return clean_text(out)


def hf_card_text(url, max_chars=DESC_MAX, timeout=DESC_TIMEOUT):
    """取 HF 模型卡的实质文字：先 README，再退回 API cardData。取不到返回空串。"""
    mid = _hf_model_id(url)
    if not mid:
        return ""
    try:
        r = requests.get(HF_README.format(id=mid), headers=HEADERS, timeout=timeout)
        if r.status_code == 200:
            text = hf_card_clean(r.text, max_chars)
            if text:
                return text
    except Exception:
        pass
    # README 拿不到（404/超时/门禁模型）：看 cardData 里有没有长文本字段
    try:
        d = requests.get(HF_API.format(id=mid), headers=HEADERS, timeout=timeout,
                         params={"full": "true"}).json()
        cd = (d or {}).get("cardData") or {}
        for k, v in cd.items():
            if k in _HF_META_KEYS or not isinstance(v, str):
                continue
            # cardData 里常见整段就是一个链接（demo/playground），不能当描述
            v = clean_text(_URL.sub(" ", clean_text(v)))
            if len(v) < 30 or _HF_TEMPLATE.search(v):
                continue
            return v[:max_chars]
    except Exception:
        pass
    return ""


def get(url, **kw):
    headers = dict(HEADERS)
    # 只给 GitHub API 带凭证，不要把 token 发给其它站点
    if GH_TOKEN and url.startswith("https://api.github.com"):
        headers["Authorization"] = "Bearer " + GH_TOKEN
    r = requests.get(url, headers=headers, timeout=30, **kw)
    r.raise_for_status()
    return r


def _parse_rss_time(entry):
    """解析 RSS 条目的发布时间，返回 datetime 或 None"""
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            try:
                from time import mktime
                return datetime.fromtimestamp(mktime(t), tz=timezone.utc)
            except Exception:
                pass
    for key in ("published", "updated"):
        s = entry.get(key, "")
        if s:
            try:
                return parsedate_to_datetime(s)
            except Exception:
                pass
    return None


def _is_recent(entry, max_hours=RSS_MAX_HOURS):
    """判断 RSS 条目是否在 max_hours 小时内。无时间戳则保留（兼容部分 RSS）"""
    t = _parse_rss_time(entry)
    if t is None:
        return True
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_hours)
    return t >= cutoff


def fetch_github_trending(limit=8):
    """GitHub 今日趋势榜（网页抓取，失败自动重试 2 次）"""
    from bs4 import BeautifulSoup
    items = []
    for attempt in range(3):
        try:
            soup = BeautifulSoup(get("https://github.com/trending?since=daily").text, "html.parser")
            for row in soup.select("article.Box-row")[:limit]:
                a = row.select_one("h2 a")
                if not a:
                    continue
                name = "/".join(a.get_text(strip=True).split())
                desc_tag = row.select_one("p")
                stars_tag = row.select_one("a.Link--muted")
                lang_tag = row.select_one('[itemprop="programmingLanguage"]')
                items.append({
                    "source": "GitHub 趋势榜",
                    "title": name,
                    "url": "https://github.com" + a["href"],
                    "description": desc_tag.get_text(strip=True) if desc_tag else "",
                    "extra": f"{lang_tag.get_text(strip=True) if lang_tag else ''} | {stars_tag.get_text(strip=True) if stars_tag else ''}",
                })
            if items:
                break
        except Exception as e:
            print(f"github trending attempt {attempt + 1} failed:", e)
    return items


def fetch_github_rising(limit=6):
    """近 7 天新建的高星项目（官方 API）"""
    items = []
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
        data = get("https://api.github.com/search/repositories",
                   params={"q": f"created:>{since} stars:>100", "sort": "stars",
                           "order": "desc", "per_page": limit}).json()
        for r in data.get("items", []):
            items.append({
                "source": "GitHub 新星项目",
                "title": r["full_name"],
                "url": r["html_url"],
                "description": r.get("description") or "",
                "extra": f"{r.get('language') or ''} | ⭐ {r['stargazers_count']} | 新建于 {r['created_at'][:10]}",
            })
    except Exception as e:
        print("github rising failed:", e)
    return items


def fetch_hackernews(limit=8):
    """Hacker News 首页中的 AI 相关热帖（Algolia 官方 API，>= 50 points）"""
    items = []
    try:
        data = get("https://hn.algolia.com/api/v1/search",
                   params={"tags": "front_page", "hitsPerPage": 100}).json()
        for h in data.get("hits", []):
            points = h.get("points", 0) or 0
            if points < HN_MIN_POINTS:
                continue
            if AI_KEYWORDS.search(h.get("title") or ""):
                items.append({
                    "source": "Hacker News",
                    "title": h["title"],
                    "url": h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
                    "description": f"{points} points | {h.get('num_comments', 0)} 评论",
                    "extra": "",
                })
            if len(items) >= limit:
                break
    except Exception as e:
        print("hackernews failed:", e)
    return items


def fetch_huggingface(limit=6):
    """HuggingFace 热门模型榜"""
    items = []
    for sort in ("likes7d", "trendingScore", "likes"):
        try:
            data = get("https://huggingface.co/api/models",
                       params={"sort": sort, "direction": -1, "limit": limit}).json()
            if not isinstance(data, list) or not data:
                continue
            for m in data:
                items.append({
                    "source": "HuggingFace 热门模型",
                    "title": m.get("id", ""),
                    "url": f"https://huggingface.co/{m.get('id','')}",
                    # 拿不到 pipeline_tag 就留空，不要用「通用」冒充描述：
                    # 空值会被 summarize 标成 grounded=false，可被审计；
                    # 「通用」看起来有内容、实际零信息，会让幻觉伪装成有依据。
                    "description": (f"任务: {m['pipeline_tag']}" if m.get("pipeline_tag") else ""),
                    "extra": f"❤ {m.get('likes', 0)} | 下载 {m.get('downloads', 0)}",
                })
            if items:
                break
        except Exception as e:
            print(f"huggingface sort={sort} failed:", e)
    return items


def fetch_producthunt(limit=6):
    """Product Hunt 最近 24h 热门产品（RSS 抓取）"""
    import feedparser
    items = []
    try:
        d = feedparser.parse(get("https://www.producthunt.com/feed").text)
        for e in d.entries[:limit]:
            title = e.get("title", "")
            link = e.get("link", "")
            desc = re.sub(r"<[^>]+>", "", e.get("summary", ""))[:200]
            pub = e.get("published", "")[:16]
            if title:
                items.append({
                    "source": "Product Hunt",
                    "title": title,
                    "url": link,
                    "description": desc,
                    "extra": pub,
                })
    except Exception as e:
        print("producthunt failed:", e)
    return items


def fetch_reddit(limit=8):
    """Reddit r/MachineLearning 热门帖子（JSON API，>= 50 upvotes）"""
    items = []
    try:
        data = get("https://www.reddit.com/r/MachineLearning/hot.json",
                   params={"limit": 50}).json()
        for child in data.get("data", {}).get("children", []):
            p = child.get("data", {})
            score = p.get("score", 0)
            if score < REDDIT_MIN_UPVOTES:
                continue
            title = p.get("title", "")
            permalink = p.get("permalink", "")
            url = f"https://www.reddit.com{permalink}" if permalink else ""
            items.append({
                "source": "Reddit ML",
                "title": title,
                "url": url,
                "description": f"{score} upvotes | {p.get('num_comments', 0)} 评论",
                "extra": "",
            })
            if len(items) >= limit:
                break
    except Exception as e:
        print("reddit failed:", e)
    return items


def _source_text(item, max_chars=DESC_MAX, timeout=DESC_TIMEOUT):
    """按来源选正文来源：HF 读模型卡，其余读文章页。"""
    if item.get("source") == "HuggingFace 热门模型":
        return hf_card_text(item.get("url", ""), max_chars, timeout)
    # 首段 + 与标题相关的段落：只看开头会漏掉结论（结论常在后文）
    return article_excerpt(item.get("url", ""), item.get("title", ""),
                           max_chars, timeout)


def enrich_thin_descriptions(items, budget=DESC_BUDGET, workers=DESC_WORKERS):
    """摘要过薄的条目补抓文章正文当 description，返回补到几条。

    约定：任何失败（403 / 超时 / 解析不出）都保留原摘要并继续；
    整批超过 budget 秒就放弃剩下的。这里绝不抛异常给主流程。
    """
    if not ENRICH_ENABLED:
        return 0
    targets = []
    for it in items:
        url = it.get("url") or ""
        if it.get("source") not in ENRICH_SOURCES:
            continue          # 只覆盖实测能抓到正文的来源，别铺开
        if not url or "news.ycombinator.com" in url:
            continue          # HN 无外链时退成讨论页，那里是评论，不是来源正文
        if is_thin_evidence(it.get("description")):
            targets.append(it)
    if not targets:
        return 0

    from concurrent.futures import ThreadPoolExecutor, as_completed

    started = time.monotonic()
    deadline = started + budget
    filled = 0
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = {pool.submit(_source_text, it, DESC_MAX, DESC_TIMEOUT): it
                   for it in targets}
        try:
            for fut in as_completed(futures, timeout=max(0.1, deadline - started)):
                item = futures[fut]
                try:
                    text = (fut.result() or "").strip()
                except Exception:
                    continue
                if text and not is_thin_evidence(text):
                    item["description"] = text[:DESC_MAX]
                    filled += 1
        except Exception:
            print("    正文补抓超出预算 %.1fs，剩余保留原摘要" % budget)
    except Exception as e:
        print("    正文补抓异常，全部保留原摘要:", e)
    finally:
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:          # Python < 3.9
            pool.shutdown(wait=False)
    if filled:
        print("    正文补抓 %d/%d 条（%.1fs）" % (filled, len(targets),
                                                time.monotonic() - started))
    return filled


def fetch_cn_news(limit=12):
    """国内 AI 媒体 RSS（量子位 / 36 氪，48h 内，AI 关键词过滤）"""
    import feedparser
    items = []
    per_feed = max(1, limit // 2)
    feeds = [
        ("量子位", "https://www.qbitai.com/feed", False),
        ("36 氪", "https://36kr.com/feed", True),
    ]
    for name, url, need_filter in feeds:
        count = 0
        try:
            d = feedparser.parse(get(url).text)
            for e in d.entries:
                title = e.get("title", "")
                # 时间过滤：只保留 48h 内
                if not _is_recent(e):
                    continue
                # 关键词过滤
                if need_filter and not (CN_KEYWORDS.search(title) or
                                        CN_KEYWORDS.search(e.get("summary", ""))):
                    continue
                items.append({
                    "source": name,
                    "title": title,
                    "url": e.get("link", ""),
                    "description": re.sub(r"<[^>]+>", "", e.get("summary", ""))[:200],
                    "extra": e.get("published", "")[:16],
                })
                count += 1
                if count >= per_feed:
                    break
        except Exception as e:
            print(f"{name} rss failed:", e)
    return items


def main():
    all_items = []
    sources_status = {}
    warnings = []

    for name, fn in [
        ("GitHub 趋势榜", fetch_github_trending),
        ("GitHub 新星项目", fetch_github_rising),
        ("Hacker News", fetch_hackernews),
        ("HuggingFace 热门模型", fetch_huggingface),
        ("Product Hunt", fetch_producthunt),
        ("Reddit ML", fetch_reddit),
        ("国内媒体", fetch_cn_news),
    ]:
        items = fn()
        sources_status[name] = len(items)
        all_items.extend(items)
        print(f"  {name}: {len(items)} 条")

        # 「整栏 0 条」是最容易被漏掉的降级：管线照样成功、邮件照发，只是少了一栏。
        if not items and name not in EXPECTED_EMPTY_SOURCES:
            msg = f"{name} 抓到 0 条 —— 不是当天没内容，多半是抓取失败或被限流"
            warnings.append(msg)
            print(f"::warning::{msg}")   # 在 Actions 运行摘要里高亮

    # 摘要过薄的补一次正文当 description（失败一律保留原摘要，见函数内约定）
    try:
        enrich_thin_descriptions(all_items)
    except Exception as e:          # 兜底：补抓出任何问题都不影响出报
        print("  正文补抓已跳过:", e)

    report = {
        "fetched_at": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M (北京时间)"),
        "items": all_items,
        "sources_status": sources_status,
        "warnings": warnings,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    if warnings:
        print("⚠️ 本次抓取有降级（日报会缺内容，但流程不算失败）：")
        for w in warnings:
            print("   -", w)
    print(f"OK: {len(all_items)} items -> {OUT}")


if __name__ == "__main__":
    main()
