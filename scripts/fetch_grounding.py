#!/usr/bin/env python3
"""按 url 取「可核验的依据」——只用官方 API，不抓页面、不烧 LLM。

输出 {url: {"summary": 摘要, "tags": [...], "via": 来源接口}}
拿不到就返回 {"summary": "", "via": "none"}，由上层决定「依据不足」怎么标注。
"""
import json
import re
import sys
import urllib.parse
import urllib.request

UA = {"User-Agent": "ai-daily-radar-grounding/1.0"}
TIMEOUT = 12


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
    d = _get("https://api.github.com/repos/" + slug)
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


def resolve(item):
    url = (item.get("url") or "").strip()
    if not url:
        return {"summary": "", "tags": [], "via": "none"}
    m = re.match(r"https?://github\.com/([^/]+/[^/#?]+)", url)
    if m:
        r = gh(m.group(1))
        if r:
            return r
    m = re.match(r"https?://huggingface\.co/(?:models/)?([^/]+/[^/#?]+)", url)
    if m:
        r = hf(m.group(1))
        if r:
            return r
    if "news.ycombinator.com" in url or "ycombinator" in url:
        r = hn(url)
        if r:
            return r
    return {"summary": "", "tags": [], "via": "none"}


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
