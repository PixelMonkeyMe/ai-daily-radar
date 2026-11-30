#!/usr/bin/env python3
"""按 url 取「可核验的依据」——官方 API 优先，文章页兜底抓正文。不烧 LLM。

输出 {url: {"summary": 摘要, "tags": [...], "via": 来源接口}}
拿不到就返回 {"summary": "", "via": "none"}，由上层决定「依据不足」怎么标注。

via 取值：
  github_api / hf_api / hn_api  官方 API（首选，永远优先）
  article_html                  普通文章页，抓 HTML 正文（兜底）
  none                          都取不到
已有官方 API 的站点（GitHub/HF/HN）API 失败时**不回落到抓页面**，避免把噪声当依据。
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

UA = {"User-Agent": "ai-daily-radar-grounding/1.0"}
TIMEOUT = 12
# GitHub 匿名 60 次/小时，审计上百条必然打穿；有 token 就用（Actions 里自带）
GH_TOKEN = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()

# ─── 文章页兜底 ───────────────────────────────────────────────
PAGE_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}
ARTICLE_MAX = 400        # 正文截断长度（字）
ARTICLE_MIN = 60         # 少于这个字数算没取到
HTML_CAP = 800_000       # 只读前 800KB，够正文了
THROTTLE = 0.3           # 同站两次抓取的最小间隔（秒）
# 正文容器候选，按优先级；命中「有 ≥120 字段落」即采用
ARTICLE_SELECTORS = ("article", "div.article-content", "div.article",
                     "div.post-content", "div.entry-content",
                     "div.rich_media_content", "div.content", "main", "body")
SKIP_TAGS = ("script", "style", "nav", "header", "footer", "aside", "form",
             "noscript", "svg")
# 段落级噪声：署名、导流、版权
NOISE = re.compile(r"发自|公众号|扫码|关注我们|责任编辑|本文来自|点击查看|"
                   r"更多精彩|原标题|上一篇|下一篇|相关阅读|免责声明")
# 站点固定文案：抓来当「依据」比没有依据更糟（会把无关正文当事实）
BOILERPLATE = re.compile(r"arXivLabs|arXiv is committed|cookie|Cookie|"
                         r"subscribe|Subscribe|newsletter|Sign in|sign up|"
                         r"Enable JavaScript|您的浏览器|版权所有|沪ICP|京ICP")
# 这些站点压根不返回正文，抓了也是白抓
NO_ARTICLE_HOSTS = ("twitter.com", "x.com", "youtube.com", "youtu.be",
                    "m.youtube.com", "weibo.com", "mp.weixin.qq.com")

_last_hit = {}


def _throttle(host):
    prev = _last_hit.get(host)
    if prev is not None:
        wait = THROTTLE - (time.time() - prev)
        if wait > 0:
            time.sleep(wait)
    _last_hit[host] = time.time()


def _fetch_html(url, timeout=TIMEOUT):
    """取 HTML 原文。失败返回 None（不抛异常，由调用方判空）。"""
    host = urllib.parse.urlparse(url).netloc
    if host in NO_ARTICLE_HOSTS:
        return None
    _throttle(host)
    try:
        req = urllib.request.Request(url, headers=PAGE_UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status != 200:
                return None
            raw = r.read(HTML_CAP)
            charset = r.headers.get_content_charset()
    except Exception:
        return None
    for enc in ([charset] if charset else []) + ["utf-8", "gb18030"]:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def _paragraphs(soup):
    """取正文段落：优先文章容器，逐段过滤噪声与重复。"""
    for sel in ARTICLE_SELECTORS:
        node = soup.select_one(sel)
        if node is None:
            continue
        paras, seen, total = [], set(), 0
        for p in node.find_all("p"):
            t = _clean(p.get_text())
            if len(t) < 20 or NOISE.search(t) or BOILERPLATE.search(t) or t in seen:
                continue
            seen.add(t)
            paras.append(t)
            total += len(t)
        if total >= 120:
            return paras
    return []


_CJK_STOP = {"我们", "他们", "这个", "那个", "什么", "一个", "可以", "已经",
             "但是", "因为", "所以", "如果", "就是", "没有", "不是", "开始"}


def _title_keywords(title):
    """从标题抽关键词：中文 2-3 字片段 + 拉丁词，用于挑相关段落"""
    kws = []
    for run in re.findall(r"[一-鿿]{2,}", title or ""):
        for n in (3, 2):
            for i in range(len(run) - n + 1):
                w = run[i:i + n]
                if w not in _CJK_STOP and w not in kws:
                    kws.append(w)
    for w in re.findall(r"[A-Za-z][A-Za-z0-9.+-]{2,}", title or ""):
        if w.lower() not in kws:
            kws.append(w.lower())
    return kws[:24]


def article_excerpt(url, title="", max_chars=900, timeout=TIMEOUT):
    """首段 + 与标题相关的 2-3 段，总长有上限。

    只看开头 N 字常常错过关键信息（结论往往在后文），按标题相关度补几段；
    但仍然绝不把全文塞进 prompt。
    """
    from bs4 import BeautifulSoup

    html = _fetch_html(url, timeout=timeout)
    if not html:
        return ""
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return ""
    for bad in soup(SKIP_TAGS):
        bad.decompose()
    paras = _paragraphs(soup)
    if not paras:
        return article_text(url, max_chars, timeout)

    kws = _title_keywords(title)
    scored = []
    for idx, p_ in enumerate(paras[1:], start=1):
        low = p_.lower()
        score = sum(1 for k in kws if k in low)
        if score:
            scored.append((score, idx))
    scored.sort(key=lambda x: (-x[0], x[1]))
    # 首段打头，其后按相关度补段，直到用满预算（最多 8 段）
    order = [0] + [idx for _, idx in scored if idx != 0][:20]
    ordered = [paras[i] for i in order]

    out, total = [], 0
    for p_ in ordered:
        if total >= max_chars:
            break
        room = max_chars - total
        piece = p_ if len(p_) <= room else p_[:room]
        out.append(piece)
        total += len(piece)
    text = _clean(" ".join(out))
    return text if len(text) >= ARTICLE_MIN else article_text(url, max_chars, timeout)


def article_text(url, max_chars=ARTICLE_MAX, timeout=TIMEOUT):
    """抓文章页正文纯文本并截断。取不到（或太短）返回空串。

    审计层的 article() 和抓取层补 description 共用这一份解析，避免两套规则漂移。
    """
    from bs4 import BeautifulSoup

    html = _fetch_html(url, timeout=timeout)
    if not html:
        return ""
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return ""
    for bad in soup(SKIP_TAGS):
        bad.decompose()

    body = _clean(" ".join(_paragraphs(soup)))[:max_chars]
    if len(body) >= ARTICLE_MIN:
        return body

    # 段落不够（产品页、聚合页）：退到 og:description / meta description
    for attr, val in (("property", "og:description"), ("name", "description")):
        m = soup.find("meta", attrs={attr: val})
        desc = _clean(m.get("content")) if m and m.get("content") else ""
        if len(desc) >= 30:
            return desc[:max_chars]
    return ""


def article(url):
    """抓普通文章页正文首段（≤400 字）。这是 API 取不到时的兜底。"""
    text = article_text(url)
    if not text:
        return None
    return {"summary": text, "tags": [], "via": "article_html"}


def _get(url, headers=None):
    h = dict(UA)
    if headers:
        h.update(headers)
    try:
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def gh(slug):
    headers = {"Accept": "application/vnd.github+json"}
    if GH_TOKEN:
        headers["Authorization"] = "Bearer " + GH_TOKEN
    d = _get("https://api.github.com/repos/" + slug, headers)
    if not d or d.get("message"):
        return None
    parts = []
    if d.get("description"):
        parts.append(d["description"].strip())
    meta = []
    if d.get("language"):
        meta.append(d["language"])
    if d.get("stargazers_count") is not None:
        meta.append("★%s" % d["stargazers_count"])
    if d.get("topics"):
        meta.append("标签:" + "/".join(d["topics"][:5]))
    if meta:
        parts.append("(" + " · ".join(meta) + ")")
    tags = list(d.get("topics") or [])
    return {"summary": " ".join(parts).strip(), "tags": tags, "via": "github_api"}


def hf(model_id):
    d = _get("https://huggingface.co/api/models/" + model_id)
    if not d:
        return None
    parts = []
    pt = d.get("pipeline_tag")
    if pt:
        parts.append("pipeline: %s" % pt)
    cd = d.get("cardData") or {}
    for k in ("model_type", "architecture", "license", "base_model"):
        v = cd.get(k)
        if isinstance(v, list):
            v = v[0] if v else ""
        if v:
            parts.append("%s: %s" % (k, v))
    tags = [t for t in (d.get("tags") or []) if not t.startswith("license:")]
    summary = " | ".join(parts)
    if tags:
        summary += " || tags: " + ", ".join(tags[:10])
    return {"summary": summary.strip(), "tags": tags, "via": "hf_api"}


def hn(url):
    d = _get("https://hn.algolia.com/api/v1/search?query=" +
             urllib.parse.quote(url) + "&restrictSearchableAttributes=url")
    hits = (d or {}).get("hits") or []
    if not hits:
        return None
    h = hits[0]
    txt = re.sub(r"<[^>]+>", " ", h.get("story_text") or h.get("title") or "")
    return {"summary": re.sub(r"\s+", " ", txt).strip()[:600],
            "tags": [], "via": "hn_api"}


def _none():
    return {"summary": "", "tags": [], "via": "none"}


def resolve(item):
    url = (item.get("url") or "").strip()
    if not url:
        return _none()
    api_host = False          # 命中官方 API 站点：失败也不抓页面
    m = re.match(r"https?://github\.com/([^/]+/[^/#?]+)", url)
    if m:
        api_host = True
        r = gh(m.group(1))
        if r:
            return r
    m = re.match(r"https?://huggingface\.co/(?:models/)?([^/]+/[^/#?]+)", url)
    if m:
        api_host = True
        r = hf(m.group(1))
        if r:
            return r
    if "news.ycombinator.com" in url or "ycombinator" in url:
        api_host = True
        r = hn(url)
        if r:
            return r
    if api_host:
        return _none()
    r = article(url)
    return r or _none()


def main():
    data = json.load(sys.stdin) if not sys.argv[1:] else \
        [{"url": u} for u in sys.argv[1:]]
    out = {}
    for it in data:
        u = it.get("url")
        if u:
            out[u] = resolve(it)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
