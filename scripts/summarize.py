"""调用 Qwen 生成摘要 + Kimi 评分，把 raw.json 变成 report.json"""
import json
import os
import re
import sys
import time

import requests

BASE = os.path.join(os.path.dirname(__file__), "..")
RAW = os.path.join(BASE, "data", "raw.json")
OUT_DIR = os.path.join(BASE, "data", "reports")

# Kimi 配置（仅用于 importance 评分）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
KIMI_API_KEY = os.environ.get("MOONSHOT_API_KEY", "").strip()
KIMI_MODEL = os.environ.get("KIMI_MODEL", "kimi-k2.6")
KIMI_API_URL = "https://api.moonshot.cn/v1/chat/completions"

# Qwen 配置（用于摘要生成）
QWEN_API_KEY = os.environ.get("QWEN_API_KEY", "").strip()
QWEN_MODEL = os.environ.get("QWEN_MODEL", "qwen-plus")
QWEN_API_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"

# Token 计数
_token_log = {"kimi_prompt": 0, "kimi_completion": 0, "qwen_prompt": 0, "qwen_completion": 0}

# ─── 依据厚薄：物理约束，不靠 prompt 劝说 ────────────────────────
# 来源只给「零领域信息」的描述时（空 / 只剩 pipeline 标签 / 只剩热度数字），
# 模型手里没有任何事实，却仍被要求回答「对行业有什么用」——Sulphur-3 被写成
# 「简化版 ChatGPT」就是这一步失控。prompt 里加一句「别编」是道德劝说，模型可以
# 不听；这里改成：判定 → 换一套不请求该字段的 prompt → 返回后再强制清空。
EVIDENCE_MIN_CHARS = 30


def is_thin_evidence(desc):
    """一行判定：描述薄到不足以支撑「对本行业有什么用」时返回 True。

    四条命中任一即薄：
      1. 空描述
      2. 只剩一行 pipeline 标签（HF），如「任务: text-to-video」
      3. 只剩热度数字（HN / Reddit），如「59 points | 22 评论」
      4. 去掉上述之外，正文不足 EVIDENCE_MIN_CHARS 字
    """
    t = re.sub(r"\s+", " ", desc or "").strip()
    if not t:
        return True
    if re.match(r"^任务: ?\S+$", t):                 # HF：只剩类型标签
        return True
    if re.match(r"^\d+ (points|upvotes)\b", t):      # HN / Reddit：只剩热度
        return True
    return len(t) < EVIDENCE_MIN_CHARS


# 薄依据不给「对行业有什么用」时，卡片上显示的替代文案
THIN_INDUSTRY_NOTE = "依据不足，无法判断对本行业的价值"

# Qwen 摘要生成提示词（不含 importance，由 Kimi 单独评分）
QWEN_SUMMARY_PROMPT = """你是一位资深的 AI 与开源技术分析师，服务对象是一位【完全不懂编程】的用户。

【用户背景】
- 行业：中国智慧交通（含智慧高速）、智慧消防
- 当前项目：高速公路和轨道业务板块的施工成本管控系统
- 身份：业务/管理人员，非技术人员

【任务】
对输入的每一条资讯/项目，输出严格 JSON（数组，每个元素对应一条），字段如下：
{
  "title": "原标题（保持原样）",
  "url": "原链接（保持原样）",
  "source": "来源（保持原样）",
  "brief": "一句话概述这是什么，不超过 40 字，大白话",
  "what": "这是什么？1-2 句大白话，禁止堆砌术语",
  "industry_use": "对用户的行业（智慧交通/智慧高速/智慧消防/施工成本管控）有什么用？1-2 句。关联弱就直说，禁止硬扯",
  "capability": "这能干什么？解决什么具体问题，1-2 句",
  "assessment": "评估和判断：成熟度、热度是否真实、是否值得关注，中立，1-2 句",
  "risk": "风险是什么？适合应用在哪里？1-2 句"
}

【要求】
- 只输出 JSON 数组本身，不要输出任何其他文字、不要用 markdown 代码块包裹
- 所有解读用简体中文，语气中立，不吹不黑
- 评估要有依据，不确定就说不确定"""

# Kimi importance + maturity 评分提示词
KIMI_SCORE_PROMPT = """你是一位资深的 AI 与开源技术分析师。
【用户背景】行业：中国智慧交通（含智慧高速）、智慧消防、施工成本管控。身份：业务/管理人员，非技术人员。

【任务】
对以下每条资讯，输出一个 JSON 数组，每个元素包含：
{"title": "条目标题（保持原样）", "url": "条目url（保持原样）", "importance": 1到5的整数, "maturity": "S/A/B之一"}

importance 评分标准：
5 = 与用户行业直接相关 + 已有落地案例/POC，强烈建议关注
4 = 与用户行业有较强关联 + 技术成熟可落地，值得关注
3 = 与用户行业有一定关联，可以留意
2 = 与用户行业关联较弱，但技术趋势值得了解
1 = 与用户行业基本无关

maturity 成熟度标准：
S = 已规模化应用（有公开生产案例、商业部署）
A = 有 POC/试点（技术验证通过，有实际测试）
B = 有 demo/开源可用（未验证落地，仅技术展示）

【要求】
- 只输出 JSON 数组，不要其他文字，不要 markdown 代码块
- 必须为每条资讯给出评分，不要遗漏
- title 和 url 必须与输入清单一字不差，不得改写、截断或翻译
- maturity 判断依据：GitHub stars、文档完整度、是否有案例研究、是否提到生产部署"""

SYNTHESIS_PROMPT = """你是一位资深的 AI 与开源技术分析师，服务对象是一位【完全不懂编程】的用户。

【用户背景】
- 行业：中国智慧交通（含智慧高速）、智慧消防
- 当前项目：高速公路和轨道业务板块的施工成本管控系统
- 身份：业务/管理人员，非技术人员

【任务】
以下是今天（{date}）科技雷达抓到的 {count} 条资讯清单（标题+简述）。
请输出"今日总结"，严格 JSON（不要 markdown 代码块，不要任何其他文字）：
{{
  "overview": "今日总览：3-4 句大白话概括今天 AI/开源圈的整体态势",
  "conclusions": ["结论1", "结论2", "结论3"],
  "top_picks": [{{"title": "今日最值得关注的条目标题", "reason": "为什么，1 句"}}],
  "industry_use": "今日内容对用户行业的整体启示：哪些动向值得智慧交通/智慧高速/智慧消防/施工成本管控领域留意，2-3 句。无直接关联就直说",
  "risks": "今日信息中需要警惕的风险（夸大宣传/合规/落地难度等），2 句"
}}

【要求】
- conclusions 给 3-5 条，每条是一个有判断、有态度的结论句，不是资讯复述
- top_picks 最多 3 条，title 必须与输入清单一字不差
- 全部用简体中文，中立，不吹不黑"""


def _post_json(api_url, api_key, payload, label="api"):
    """通用 API 调用，带 token 计数"""
    for attempt in range(3):
        try:
            r = requests.post(api_url, json=payload, timeout=300,
                              headers={"Authorization": f"Bearer {api_key}"})
            r.raise_for_status()
            data = r.json()
            usage = data.get("usage", {})
            # Token 计数
            if "kimi" in label:
                _token_log["kimi_prompt"] += usage.get("prompt_tokens", 0)
                _token_log["kimi_completion"] += usage.get("completion_tokens", 0)
            else:
                _token_log["qwen_prompt"] += usage.get("prompt_tokens", 0)
                _token_log["qwen_completion"] += usage.get("completion_tokens", 0)
            # 机读账本（docs/usage.tsv）：计量失败不影响日报生成
            try:
                from usage_ledger import log_usage
                log_usage(payload.get("model", label),
                          usage.get("prompt_tokens", 0),
                          usage.get("completion_tokens", 0),
                          runner="gh-actions-daily" if os.environ.get("GITHUB_ACTIONS") else "local",
                          notes=f"summarize:{label}")
            except Exception as _le:
                print(f"[usage_ledger] 跳过: {_le}")
            content = data["choices"][0]["message"]["content"].strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0]
            return json.loads(content)
        except Exception as e:
            print(f"{label} attempt {attempt + 1} failed: {e}")
            if attempt < 2:
                time.sleep(10)
    return None


def call_qwen_summary(items, retries=2):
    """Qwen 生成摘要字段（不含 importance）"""
    payload = {
        "model": QWEN_MODEL,
        "messages": [
            {"role": "system", "content": QWEN_SUMMARY_PROMPT},
            {"role": "user", "content": "请解读以下资讯：\n" + json.dumps(items, ensure_ascii=False)},
        ],
    }
    return _post_json(QWEN_API_URL, QWEN_API_KEY, payload, label="qwen")


# 薄依据专用提示词：不请求 industry_use / capability，且明确限制在「来源写了的事实」内。
# 注意：这段 prompt 只是第一道，真正兜底的是 apply_thin_evidence() 的事后强制清空。
THIN_SUMMARY_PROMPT = """你是一位资深的 AI 技术编辑，服务对象是关注 AI 落地的业务/管理人员。

【任务】
对输入的每一条资讯，输出严格 JSON（数组，每个元素对应一条），字段如下：
{
  "title": "原标题（保持原样）",
  "url": "原链接（保持原样）",
  "source": "来源（保持原样）",
  "brief": "一句话说明这是什么，不超过 40 字",
  "what": "只写下文给出的事实：它是什么、属于哪一类。不补充来源里没有的能力",
  "assessment": "基于标题和类型做谨慎判断，1-2 句；信息不足就直接说信息不足",
  "risk": "可能的局限或不确定之处，1-2 句"
}

【硬约束】
- 这些条目的来源只提供了一行类型标签或热度数字，事实极少
- 只能使用输入里出现的信息，标题之外的推测一律不写
- 禁止编造使用场景：不写「比如上传一张照片」「适合用在某工地上」这类具体例子
- 不输出「对某个行业有什么用」——这个字段由系统统一标注，缺失是正确结果
- 只输出 JSON 数组本身，不要用 markdown 代码块包裹，不要任何其他文字"""


def call_qwen_summary_thin(items, retries=2):
    """薄依据条目单独调用：请求的字段里没有 industry_use / capability"""
    payload = {
        "model": QWEN_MODEL,
        "messages": [
            {"role": "system", "content": THIN_SUMMARY_PROMPT},
            {"role": "user", "content": "请解读以下资讯：\n" + json.dumps(items, ensure_ascii=False)},
        ],
    }
    return _post_json(QWEN_API_URL, QWEN_API_KEY, payload, label="qwen")


# 场景编造标记：出现这些词，说明模型在补「具体怎么用」，薄依据下不允许保留
SCENARIO_PATTERN = re.compile(
    r"例如|比如|譬如|举例|上传|施工现场|工地|工程现场|图纸|照片|截图|"
    r"演示|典型用法|可以这样用|想象一下")
_SENT_SPLIT = re.compile(r"(?<=[。！？；!?;\n])")


def _strip_scenarios(text, fallback):
    """逐句删掉含场景标记的句子；删空了就给一句如实兜底。"""
    if not text:
        return ""
    kept = [s for s in _SENT_SPLIT.split(text)
            if s.strip() and not SCENARIO_PATTERN.search(s)]
    out = "".join(kept).strip()
    return out if out else (fallback or "")


def thin_index(items):
    """把「薄依据」的来源描述归到 url / title 索引上，供事后约束使用。"""
    by_url, by_title = {}, {}
    for it in items:
        desc = it.get("description") or ""
        if not is_thin_evidence(desc):
            continue
        if it.get("url"):
            by_url[it["url"]] = desc
        by_title[it.get("title", "")] = desc
    return by_url, by_title


def apply_thin_evidence(analyzed, thin_urls, thin_titles):
    """物理约束：薄依据条目不谈行业价值、不写能力，并删掉编造的场景句。

    对「依据充分」的条目不碰任何字段（原样返回），保证它们完全不变。
    返回被约束的条数，便于日志核对。
    """
    hit = 0
    for a in analyzed:
        url = a.get("url") or ""
        title = a.get("title") or ""
        if url in thin_urls:
            desc = thin_urls[url]
        elif title in thin_titles:
            desc = thin_titles[title]
        else:
            continue
        hit += 1
        desc = (desc or "").strip()
        fallback = ("来源只提供了「%s」，无法确认具体能力。" % desc) if desc \
            else "来源未提供描述，无法确认具体能力。"
        a["industry_use"] = ""          # 不生成，改由卡片统一标注
        a["capability"] = ""            # 「解决什么具体问题」就是场景发生器，直接不给
        a["what"] = _strip_scenarios(a.get("what"), fallback)
        for key in ("brief", "assessment", "risk"):
            a[key] = _strip_scenarios(a.get(key), "")
        a["evidence_thin"] = True
    return hit


def _merge_in_input_order(items, results):
    """按输入清单顺序还原 LLM 结果（分批 + 分组调用会打乱顺序）。"""
    pool = {}
    for r in results:
        for k in (r.get("url") or "", r.get("title") or ""):
            if k:
                pool.setdefault(k, []).append(r)
                break
    ordered, used = [], set()
    for it in items:
        for k in (it.get("url") or "", it.get("title") or ""):
            lst = pool.get(k)
            if lst:
                r = lst.pop(0)
                if id(r) not in used:
                    used.add(id(r))
                    ordered.append(r)
                break
    left = [r for lst in pool.values() for r in lst if id(r) not in used]
    return ordered + left if ordered else results


def call_kimi_score(items, retries=2):
    """Kimi 只做 importance 评分"""
    payload = {
        "model": KIMI_MODEL,
        "thinking": {"type": "disabled"},
        "messages": [
            {"role": "system", "content": KIMI_SCORE_PROMPT},
            {"role": "user", "content": "请评分以下资讯：\n" + json.dumps(items, ensure_ascii=False)},
        ],
    }
    return _post_json(KIMI_API_URL, KIMI_API_KEY, payload, label="kimi")


def call_kimi_synthesis(items, date_str, retries=2):
    """Kimi 生成今日总结（日报合成）"""
    payload = {
        "model": KIMI_MODEL,
        "thinking": {"type": "disabled"},
        "messages": [
            {"role": "user", "content":
                SYNTHESIS_PROMPT.format(date=date_str, count=len(items))
                + "\n\n【今日资讯清单】\n" + json.dumps(items, ensure_ascii=False)},
        ],
    }
    return _post_json(KIMI_API_URL, KIMI_API_KEY, payload, label="kimi")


# 旧 SYSTEM_PROMPT 用于 Kimi 全量解读 fallback（无 Qwen 时）
_KIMI_FULL_PROMPT = """你是一位资深的 AI 与开源技术分析师，服务对象是一位【完全不懂编程】的用户。

【用户背景】
- 行业：中国智慧交通（含智慧高速）、智慧消防
- 当前项目：高速公路和轨道业务板块的施工成本管控系统
- 身份：业务/管理人员，非技术人员

【任务】
对输入的每一条资讯/项目，输出严格 JSON（数组，每个元素对应一条），字段如下：
{
  "title": "原标题（保持原样）",
  "url": "原链接（保持原样）",
  "source": "来源（保持原样）",
  "brief": "一句话概述这是什么，不超过 40 字，大白话",
  "what": "这是什么？1-2 句大白话，禁止堆砌术语",
  "industry_use": "对用户的行业（智慧交通/智慧高速/智慧消防/施工成本管控）有什么用？1-2 句。关联弱就直说，禁止硬扯",
  "capability": "这能干什么？解决什么具体问题，1-2 句",
  "assessment": "评估和判断：成熟度、热度是否真实、是否值得关注，中立，1-2 句",
  "risk": "风险是什么？适合应用在哪里？1-2 句",
  "importance": 1到5的整数，表示对用户背景的推荐关注度（5=强烈建议关注）
}

【要求】
- 只输出 JSON 数组本身，不要输出任何其他文字、不要用 markdown 代码块包裹
- 所有解读用简体中文，语气中立，不吹不黑
- 评估要有依据，不确定就说不确定"""


def _call_kimi_full(items, retries=2):
    """Kimi 全量解读（仅 fallback，无 Qwen 时使用）"""
    payload = {
        "model": KIMI_MODEL,
        "thinking": {"type": "disabled"},
        "messages": [
            {"role": "system", "content": _KIMI_FULL_PROMPT},
            {"role": "user", "content": "请解读以下资讯：\n" + json.dumps(items, ensure_ascii=False)},
        ],
    }
    return _post_json(KIMI_API_URL, KIMI_API_KEY, payload, label="kimi")


def main():
    has_qwen = bool(QWEN_API_KEY)
    has_kimi = bool(KIMI_API_KEY)

    if not has_qwen and not has_kimi:
        print("未设置 QWEN_API_KEY 和 MOONSHOT_API_KEY，跳过 AI 解读，生成纯榜单报告")
        analyzed = None
        summary = None
    else:
        raw = json.load(open(RAW, encoding="utf-8"))
        items = [{"title": i["title"], "url": i["url"], "source": i["source"],
                  "description": i.get("description", ""), "extra": i.get("extra", "")}
                 for i in raw["items"]]

        analyzed = None
        # 依据厚薄索引：薄的一次性算出来，两个分支（Qwen / Kimi 兜底）共用
        thin_urls, thin_titles = thin_index(items)
        thin_items = [it for it in items if is_thin_evidence(it.get("description"))]
        suf_items = [it for it in items if not is_thin_evidence(it.get("description"))]

        def _enforce(an):
            """物理约束：对薄依据条目清空行业价值/能力并删场景句（两条生成路径共用）"""
            if not an:
                return
            n = apply_thin_evidence(an, thin_urls, thin_titles)
            if n:
                print(f"  依据过薄 {n} 条：已清空行业价值/能力，并删除场景举例")

        if has_qwen:
            # Step 1: Qwen 生成摘要字段（不含 importance）
            print("Step 1: Qwen 生成摘要...")
            chunk = 18
            qwen_results = []
            # 依据充分：提示词与请求体保持原样，不改一个字
            for i in range(0, len(suf_items), chunk):
                part = call_qwen_summary(suf_items[i:i + chunk])
                if part:
                    qwen_results.extend(part)
                else:
                    print(f"  第 {i // chunk + 1} 批 Qwen 摘要失败")
            # 依据过薄：换成不请求 industry_use / capability 的提示词
            if thin_items:
                print(f"  依据过薄 {len(thin_items)} 条，走受限提示词")
                for i in range(0, len(thin_items), chunk):
                    part = call_qwen_summary_thin(thin_items[i:i + chunk])
                    if part:
                        qwen_results.extend(part)
                    else:
                        print(f"  薄依据第 {i // chunk + 1} 批 Qwen 摘要失败")
            if qwen_results:
                print(f"  Qwen 完成 {len(qwen_results)} 条摘要")
                analyzed = _merge_in_input_order(items, qwen_results)
                _enforce(analyzed)
            else:
                analyzed = None

        if has_kimi and analyzed:
            # Step 2: Kimi 评分 importance + maturity
            print("Step 2: Kimi 评分 importance + maturity...")
            score_items = [{"title": a["title"], "url": a.get("url", ""),
                            "source": a.get("source", ""),
                            "brief": a.get("brief", ""),
                            "what": a.get("what", "")}
                           for a in analyzed]
            scores = call_kimi_score(score_items)
            if scores:
                # 双层对齐：url 精确匹配优先，title 兜底（防 LLM 改写标题导致错配）
                score_by_url = {s.get("url", ""): s for s in scores if s.get("url")}
                score_by_title = {s["title"]: s for s in scores}
                for a in analyzed:
                    hit = score_by_url.get(a.get("url", "")) or score_by_title.get(a["title"])
                    a["importance"] = hit.get("importance", 3) if hit else 3
                    a["maturity"] = hit.get("maturity", "B") if hit else "B"
                url_hits = sum(1 for a in analyzed if score_by_url.get(a.get("url", "")))
                print(f"  Kimi 完成 {len(scores)} 条评分（url 匹配 {url_hits}/{len(analyzed)}）")
            else:
                print("  Kimi 评分失败，使用默认 importance=3, maturity=B")
                for a in analyzed:
                    a.setdefault("importance", 3)
                    a.setdefault("maturity", "B")
        elif has_kimi and not analyzed:
            # 无 Qwen 时，Kimi 做全量解读（兼容旧逻辑）
            print("Step 1 (fallback): Kimi 全量解读...")
            chunk = 18
            kimi_results = []
            for i in range(0, len(items), chunk):
                part = _call_kimi_full(items[i:i + chunk])
                if part:
                    kimi_results.extend(part)
                else:
                    print(f"  第 {i // chunk + 1} 批 Kimi 全量解读失败")
            analyzed = kimi_results if kimi_results else None
            _enforce(analyzed)

        # Token 日志
        total = _token_log["kimi_prompt"] + _token_log["kimi_completion"] + \
                _token_log["qwen_prompt"] + _token_log["qwen_completion"]
        print(f"Token 统计: Kimi(in={_token_log['kimi_prompt']},out={_token_log['kimi_completion']}) "
              f"Qwen(in={_token_log['qwen_prompt']},out={_token_log['qwen_completion']}) "
              f"总计={total}")

        if analyzed:
            brief_items = [{"title": a.get("title"), "source": a.get("source"),
                            "brief": a.get("brief", ""), "importance": a.get("importance", 3)}
                           for a in analyzed]
            summary = call_kimi_synthesis(brief_items, raw["fetched_at"][:10])
        else:
            summary = None

    raw = json.load(open(RAW, encoding="utf-8"))
    date_str = raw["fetched_at"][:10]
    os.makedirs(OUT_DIR, exist_ok=True)

    # pipeline 版本标记：用于 Phase 3 就绪度检测区分不同评分架构的数据
    if has_qwen and analyzed:
        pipeline_ver = "split"      # 方案C: Qwen摘要 + Kimi评分
    elif has_kimi and analyzed:
        pipeline_ver = "kimi_full"  # 旧架构: Kimi 全量解读
    else:
        pipeline_ver = "none"       # 无 AI

    if analyzed:
        # 双层对齐：url 精确匹配优先，title 兜底
        extra_by_url = {i.get("url", ""): i for i in raw["items"] if i.get("url")}
        extra_by_title = {i["title"]: i for i in raw["items"]}
        for a in analyzed:
            src = extra_by_url.get(a.get("url", "")) or extra_by_title.get(a.get("title"), {})
            a.setdefault("extra", src.get("extra", ""))
            # 落盘依据：记录 AI 解读当时拿到的原文描述，便于事后审计「是否无依据生成」
            _desc = (src.get("description") or "").strip()
            a["description"] = _desc
            _thin = is_thin_evidence(_desc)
            # 依据薄 = 没有可用事实，不算「有依据」；卡片据此显示「未作行业判断」
            a["grounded"] = bool(_desc) and not _thin
            if _thin:
                a["evidence_thin"] = True
        report = {"date": date_str, "fetched_at": raw["fetched_at"],
                  "ai_enabled": True, "pipeline": pipeline_ver,
                  "summary": summary, "items": analyzed}
    else:
        report = {"date": date_str, "fetched_at": raw["fetched_at"],
                  "ai_enabled": False, "pipeline": pipeline_ver,
                  "summary": summary, "items": raw["items"]}

    path = os.path.join(OUT_DIR, f"{date_str}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"OK -> {path} ({len(report['items'])} 条, AI解读={'是' if analyzed else '否'})")


if __name__ == "__main__":
    main()
