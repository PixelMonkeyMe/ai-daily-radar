"""调用 DeepSeek 生成摘要 + 评分，把 raw.json 变成 report.json"""
import json
import os
import re
import sys
import time
import urllib.parse

import requests

BASE = os.path.join(os.path.dirname(__file__), "..")
RAW = os.path.join(BASE, "data", "raw.json")
OUT_DIR = os.path.join(BASE, "data", "reports")

# Kimi 配置（仅用于 importance 评分）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
KIMI_API_KEY = os.environ.get("MOONSHOT_API_KEY", "").strip()
# 2026-12-03 迁移（Kimi model_retirement：K2 系列 2026-12 月底全部下线，含 k2.6/k2.7-code）。
# K3.1 Pro 始终开启思考模式，旧参数 thinking:{type:disabled} 不再可用，改用 reasoning_effort。
# 回滚方式：把默认值改回 "kimi-k2.6" 并恢复 thinking 参数，或设 KIMI_MODEL=kimi-k2.6。
KIMI_MODEL = os.environ.get("KIMI_MODEL", "kimi-k3.1-pro")
KIMI_API_URL = "https://api.moonshot.cn/v1/chat/completions"

# 摘要生成（2026-12-18 用户决定只保留 DeepSeek：原 Qwen 摘要改走 DeepSeek）
# 下游沿用 QWEN_* 变量名，值复用 DEEPSEEK_* 连接/模型，避免动主流程。
QWEN_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "").strip()
QWEN_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
QWEN_API_URL = os.environ.get("DEEPSEEK_API_URL", "https://api.deepseek.com/v1/chat/completions")
SUMMARY_API_KEY = QWEN_API_KEY
SUMMARY_MODEL = QWEN_MODEL
SUMMARY_API_URL = QWEN_API_URL

# DeepSeek 配置（用于评分 / 总览综合 / 全量兜底，替换 Kimi）
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "").strip()
# DeepSeek 计费范围（2026-12 核对）：只调用 chat/completions，请求体仅 model + messages，
#   **不使用** Search API(¥5/千次)、Fetch API(¥5/千次)、文件解析/OCR(¥1.5/千页)。
#   本项目的抓取（量子位正文、HF 模型卡、GitHub API）全部走自己的 urllib，不产生 DS 费用。
#   因此成本只有三项：输入 token + 输出 token + reasoning token（按输出价）。
#   若将来引入 DS 的联网/搜索工具，务必同时更新成本核算与 scripts/cost_report.py。
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
DEEPSEEK_API_URL = os.environ.get(
    "DEEPSEEK_API_URL", "https://api.deepseek.com/v1/chat/completions")

# 评分器选谁：显式 LLM_PROVIDER 优先；否则有 DeepSeek 用 DeepSeek，再否则 Kimi。
# 一键回滚：设 LLM_PROVIDER=kimi（或去掉 DEEPSEEK_API_KEY）。
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "").strip().lower()


def scorer_config():
    """返回当前评分器配置 dict；都没有则 None。"""
    p = LLM_PROVIDER
    if p not in ("kimi", "deepseek"):
        p = "deepseek" if DEEPSEEK_API_KEY else ("kimi" if KIMI_API_KEY else "")
    if p == "deepseek":
        return {"provider": "deepseek", "label": "deepseek", "model": DEEPSEEK_MODEL,
                "url": DEEPSEEK_API_URL, "key": DEEPSEEK_API_KEY, "extra": {}}
    if p == "kimi":
        # K3.1 始终思考，不再传 thinking 参数
        return {"provider": "kimi", "label": "kimi", "model": KIMI_MODEL,
                "url": KIMI_API_URL, "key": KIMI_API_KEY, "extra": {}}
    return None

# ─── 用量记账 ────────────────────────────────────────────────
# 旧实现只累加两个计数器，而且日志在「总览综合」之前打印 → 综合那一次调用永远不计数。
# 现在改成逐次调用落账（含 reasoning / cached），最后汇总进报告的 llm_usage 字段。
_CALLS = []          # [{role, model, in, out, reasoning, cached}]


def _record_call(role, payload, usage):
    """记一次调用的用量。字段缺失一律记 0，不让记账本身抛错。"""
    det_out = usage.get("completion_tokens_details") or {}
    det_in = usage.get("prompt_tokens_details") or {}
    _CALLS.append({
        "role": role,
        "model": payload.get("model", "") or role,
        "in": int(usage.get("prompt_tokens") or 0),
        "out": int(usage.get("completion_tokens") or 0),
        "reasoning": int(det_out.get("reasoning_tokens") or 0),
        "cached": int(det_in.get("cached_tokens") or 0),
    })


def usage_summary():
    """按角色汇总，供日志与报告使用"""
    by_role = {}
    for c in _CALLS:
        r = by_role.setdefault(c["role"], {"calls": 0, "in": 0, "out": 0,
                                           "reasoning": 0, "cached": 0})
        r["calls"] += 1
        for k in ("in", "out", "reasoning", "cached"):
            r[k] += c[k]
    totals = {"calls": len(_CALLS)}
    for k in ("in", "out", "reasoning", "cached"):
        totals[k] = sum(c[k] for c in _CALLS)
    return {"calls": _CALLS, "by_role": by_role, "totals": totals}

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

# ─── 否定性断言：模型拿自己的旧知识去否定来源 ────────────────────
# 模型的训练数据一定早于今天的资讯。它却拿旧知识当尺子：「官方未发布」
# 「2026 年时间戳异常，可信度低」。日报的价值恰恰是模型不知道的新东西，
# 越新越会被否定——这是立场错了，不是偶发失误。
#
# 分两级处理：
#   TIME_CLAIM  —— 基于训练截止的时间判断，**永远不可能对**，无条件删除
#   DENIAL_CLAIM—— 存在性否定，先核验官方渠道；核验不到也不许下否定结论
# 而「炒作/营销/夸大」这类判断属于观点，原文不动，只影响置信度。
TIME_CLAIM = re.compile(
    r"时间戳.{0,8}(?:异常|存疑|不实|可疑|错误)|日期.{0,8}异常|未来日期|"
    r"发布时间.{0,12}(?:未来|异常|存疑|不实|可疑)|"
    r"时间.{0,4}不符|时间线.{0,6}(?:异常|存疑)|"
    r"(?:20\d\d)年.{0,8}(?:异常|存疑|不可能|未来|虚构|作假)|"
    r"虚构时间|时间.{0,6}虚构")
DENIAL_CLAIM = re.compile(
    r"官方.{0,8}(?:未|没有|并未)(?:发布|宣布|确认|推出|上线)|"
    r"尚(?:未|无).{0,4}发布|并未发布|"
    r"并不存在|不存在(?:该|此)|查无此|"
    r"无法证实.{0,8}存在|真实性存疑")
SOFT_CLAIM = re.compile(r"炒作|营销|夸大|标题党|噱头|无法证实|缺乏实证|缺乏证据")

# 核验：官方渠道优先，Bing 仅作补充线索（免费，无 API key）
VERIFY_MAX_ITEMS = 5        # 每天最多核验几条，防个别日子爆量
# 核验要联网（Bing 公开页 + 官方站点）。出问题可设 ADR_VERIFY=0 关闭，
# 关闭后一律按「未能核实」处理——依然不会退回「未发布」式的断言。
VERIFY_ENABLED = os.environ.get("ADR_VERIFY", "1") != "0"
VERIFY_BUDGET = 30          # 单次核验总预算（秒）
VERIFY_TIMEOUT = 6
PAGES_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
VENDOR_SOURCES = (
    ("gemini", ("https://blog.google/technology/ai/",
                "https://deepmind.google/discover/blog/")),
    ("google", ("https://blog.google/technology/ai/",)),
    ("deepmind", ("https://deepmind.google/discover/blog/",)),
    ("openai", ("https://openai.com/news/",)),
    ("gpt", ("https://openai.com/news/",)),
    ("chatgpt", ("https://openai.com/news/",)),
    ("claude", ("https://www.anthropic.com/news",)),
    ("anthropic", ("https://www.anthropic.com/news",)),
    ("qwen", ("https://qwen.ai/blog",)),
    ("通义", ("https://qwen.ai/blog",)),
    ("microsoft", ("https://blogs.microsoft.com/ai/",)),
)
_TOKEN_STOP = {"the", "and", "for", "with", "from", "that", "this", "new", "how",
               "why", "what", "you", "your", "app", "api", "llm", "ai", "a", "an"}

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
            _record_call(label, payload, usage)
            content = data["choices"][0]["message"]["content"].strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0]
            return json.loads(content)
        except Exception as e:
            print(f"{label} attempt {attempt + 1} failed: {e}")
            if attempt < 2:
                time.sleep(10)
    return None


def date_context(date_str):
    """告诉模型「现在是哪天」。模型没有内置时钟，不告诉它就会拿训练截止当现在，
    看到 2026 年的条目就判「未来日期、数据异常」——那 3 条时间错误就是这么来的。"""
    d = (date_str or "").strip() or "未知"
    return ("【当前时间】\n当前日期：%s。今天抓到的资讯日期不会晚于这个日期。\n"
            "你自己的知识可能早于这个日期：不要根据自身训练知识判断某个日期是否"
            "「异常」「属于未来」或「疑似虚构」。\n" % d)


def _with_date(prompt, date_str):
    """把日期块接在系统提示词后面（系统提示词本身保持不变，便于比对）"""
    return prompt + "\n\n" + date_context(date_str)


def call_qwen_summary(items, date_str="", retries=2):
    """Qwen 生成摘要字段（不含 importance）"""
    payload = {
        "model": QWEN_MODEL,
        "messages": [
            {"role": "system", "content": _with_date(QWEN_SUMMARY_PROMPT, date_str)},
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


def call_qwen_summary_thin(items, date_str="", retries=2):
    """薄依据条目单独调用：请求的字段里没有 industry_use / capability"""
    payload = {
        "model": QWEN_MODEL,
        "messages": [
            {"role": "system", "content": _with_date(THIN_SUMMARY_PROMPT, date_str)},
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


def _tokens(text):
    """从标题里取可用于核验的词（只取拉丁字母开头的词，纯数字会到处误命中）"""
    words = re.findall(r"[A-Za-z][A-Za-z0-9.+-]{2,}", text or "")
    out, seen = [], set()
    for w in words:
        k = w.lower()
        if k in _TOKEN_STOP or k in seen:
            continue
        seen.add(k)
        out.append(w)
    return out[:6]


def _fetch_verify_page(url, timeout=VERIFY_TIMEOUT):
    """核验用取页：只读正文纯文本，失败返回空串"""
    try:
        from fetch_grounding import article_text
        return article_text(url, max_chars=4000, timeout=timeout)
    except Exception:
        return ""


# 厂商 → 权威来源：不在代码里写死，改 data/sources/official_map.json
OFFICIAL_MAP_PATH = os.path.join(BASE, "data", "sources", "official_map.json")
_OFFICIAL_MAP = None


def _official_map():
    global _OFFICIAL_MAP
    if _OFFICIAL_MAP is None:
        try:
            with open(OFFICIAL_MAP_PATH, encoding="utf-8") as f:
                _OFFICIAL_MAP = (json.load(f) or {}).get("vendors", {})
        except Exception as e:
            print("  官方来源表读取失败（核验将全部按未核验处理）:", e)
            _OFFICIAL_MAP = {}
    return _OFFICIAL_MAP


def _normalize(text):
    """归一化：小写，非字母数字/汉字一律变空格（Gemini-4-Neon → gemini 4 neon）"""
    return re.sub(r"[^0-9a-z一-鿿]+", " ", (text or "").lower()).strip()


def _phrase_tokens(title):
    """标题里的词（保留数字）——拼实体短语用"""
    words = re.findall(r"[A-Za-z][A-Za-z0-9.+-]{1,}|\d{1,3}", title or "")
    return [w for w in words if w.lower() not in _TOKEN_STOP]


def _entity_phrases(title):
    """连续实体短语，长的优先：Gemini 4 Neon → gemini 4 neon / gemini 4 / 4 neon

    必须是「连在一起的几个词」——索引页里「Gemini」和「Quantum」各自出现很常见，
    散词匹配会把不存在的产品判成存在。
    """
    toks = _phrase_tokens(title)
    alias = {a.lower() for e in _official_map().values() for a in e.get("aliases", [])}
    out = []
    for n in (4, 3, 2):
        for i in range(len(toks) - n + 1):
            win = toks[i:i + n]
            if all(t.isdigit() for t in win):
                continue                       # 纯数字短语没有辨识度
            # 窗口里至少要有一个「有辨识度」的词：非厂商名的词，或版本号数字
            if not any((t.isdigit() and len(t) >= 1) or
                       (len(t) >= 3 and t.lower() not in alias) for t in win):
                continue
            phrase = _normalize(" ".join(win))
            if phrase and phrase not in out:
                out.append(phrase)
    return out[:6]


def _readable_paragraphs(html):
    """页面里可读的正文段落（<p>）。取不到返回空串。

    用来区分「真读到了正文」和「只是 HTML/标题里撞见这个词」。
    """
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html or "", "html.parser")
        for bad in soup(("script", "style", "nav", "header", "footer")):
            bad.decompose()
        paras = [re.sub(r"\s+", " ", p.get_text(" ")).strip()
                 for p in soup.find_all("p")]
        return " ".join(x for x in paras if len(x) >= 20)
    except Exception:
        return ""


def _page_match(page, phrases, slugs=()):
    """页面上是否出现实体短语（或它的 slug 形式）。返回命中的短语，否则空串。"""
    if not page:
        return ""
    flat = _normalize(page)
    for p in phrases:
        if p and (" " + p + " ") in (" " + flat + " "):
            return p
    low = page.lower()
    for slug in slugs:
        if len(slug) >= 6 and slug in low:
            return slug
    return ""


def _slug_candidates(title):
    """从标题拼候选 slug，长的优先：Gemini 4 Neon → gemini-4-neon / gemini-4 / 4-neon"""
    words = re.findall(r"[A-Za-z][A-Za-z0-9.+]*|\d+", title or "")
    words = [w for w in words if w.lower() not in _TOKEN_STOP]
    out = []
    for n in (3, 2):
        for i in range(len(words) - n, -1, -1):
            slug = "-".join(words[i:i + n]).lower()
            if len(slug) >= 6 and slug not in out:
                out.append(slug)
    return out[:4]


def _fetch_raw(url, timeout=VERIFY_TIMEOUT):
    """核验用取页：返回 (status, html)。失败返回 (0, "")，绝不抛异常。"""
    try:
        r = requests.get(url, headers={"User-Agent": PAGES_UA}, timeout=timeout,
                         allow_redirects=True)
        return r.status_code, (r.text or "")
    except Exception:
        return 0, ""


def _detect_vendor(item):
    """从标题/正文认出厂商。返回 (key, entry) 或 (None, None)。"""
    text = " ".join(str(item.get(k) or "") for k in ("title", "description", "source"))
    low = text.lower()
    best = (None, None, -1)
    for key, entry in _official_map().items():
        for alias in entry.get("aliases", []):
            a = alias.lower()
            if a and a in low and len(a) > best[2]:
                best = (key, entry, len(a))
    return best[0], best[1]


def verify_item(item, deadline=None, timeout=VERIFY_TIMEOUT):
    """按「厂商 → 权威来源」表去官方站点核对。不走开放式搜索。

    返回 {status, evidence, source, checked}：
      found    —— 官方页面上找到该实体
      none     —— 查了官方页面但没找到（只能说明没找到，不能说明未发布）
      unmapped —— 厂商不在表里 / 拼不出实体词
    """
    title = item.get("title") or ""
    toks = _tokens(title)
    deadline = deadline or (time.time() + 15)
    key, entry = _detect_vendor(item)
    if not key or not entry or len(toks) < 2:
        return {"status": "unmapped", "evidence": "", "source": "", "checked": 0}

    slugs = _slug_candidates(title)
    # origin: map = 来源表里写死的地址；probe = 按路径模板 + 标题拼出来的试验地址
    urls = []
    for src in sorted(entry.get("sources", []), key=lambda x: x.get("tier", 9)):
        tpl = src.get("url") or ""
        if "{slug}" in tpl:
            urls.extend((tpl.replace("{slug}", s), "probe") for s in slugs)
        else:
            urls.append((tpl, "map"))
    seen, uniq = set(), []
    for u, org in urls:
        if u not in seen:
            seen.add(u)
            uniq.append((u, org))
    urls = uniq

    phrases = _entity_phrases(title)
    if not phrases:
        return {"status": "unmapped", "evidence": "", "source": "", "checked": 0}
    checked = 0
    for url, origin in urls[:5]:
        if time.time() > deadline:
            break
        status, body = _fetch_raw(url, timeout=timeout)
        if status != 200 or not body:
            continue
        checked += 1
        hit = _page_match(body, phrases, slugs)
        if hit:
            # 强度分级：读到正文 > 只在 HTML/标题里命中 > 仅搜索结果标题
            in_text = _page_match(_readable_paragraphs(body), phrases, [])
            strength = "page_text" if in_text else "page_html"
            return {"status": "found", "evidence": hit, "source": url,
                    "origin": origin, "checked": checked, "strength": strength}
    return {"status": "none", "evidence": "", "source": "",
            "checked": checked or len(urls[:5]), "strength": "none"}


def _strip_time_claims(text):
    """删掉「时间戳异常 / 未来日期」这类基于训练截止的判断。

    先去掉含该判断的括号片段，再按分句丢，尽量保留同一句里其它信息。
    """
    if not text or not TIME_CLAIM.search(text):
        return text
    t = re.sub(r"[（(][^（）()]{0,50}(?:时间戳|未来日期|时间.{0,4}不符|日期.{0,6}异常|虚构)"
               r"[^（）()]{0,50}[）)]", "", text)
    if not TIME_CLAIM.search(t):
        return re.sub(r"[（(]\s*[）)]", "", t).strip()
    # 括号剥完仍在，就整句丢掉：半句留下常常只剩「可信度低/应忽略」这类
    # 失去理由的结论，比丢掉更危险。
    out, _ = _strip_sentences(t, lambda s: bool(TIME_CLAIM.search(s)))
    return out


# 无据否定的「尾巴」：可信度低 / 应忽略 / 不要采用
VERDICT_CLAIM = re.compile(r"可信度低|不可信|不可靠|应(?:当)?(?:完全)?忽略|"
                           r"不要采用|不予关注|忽略此类|无[^，。；]{0,4}参考价值|勿采信")


def _strip_sentences(text, predicate):
    """按句删除 predicate 命中的句子；紧跟着的「可信度低/应忽略」也一并删掉。

    只删理由会留下没有依据的结论（「应完全忽略此类信息」），那比不删更危险。
    返回（新文本, 是否删过任何句子）。
    """
    out, changed, drop_next = [], False, False
    for sent in re.split(r"(?<=[。；;！!？?])", text or ""):
        if not sent.strip():
            continue
        if predicate(sent):
            changed, drop_next = True, True
            continue
        if drop_next and VERDICT_CLAIM.search(sent):
            drop_next = False
            changed = True
            continue
        drop_next = False
        out.append(sent)
    return "".join(out).strip(), changed


def _strip_denial_sentences(text):
    """删掉存在性否定句（官方未发布 / 不存在），返回（新文本, 是否删过）"""
    if not text or not DENIAL_CLAIM.search(text):
        return text, False
    return _strip_sentences(text, lambda s: bool(DENIAL_CLAIM.search(s)))


CLAIM_FIELDS = ("brief", "what", "capability", "assessment", "risk")


# ─── 断言必须带归属、必须带证据 ────────────────────────────────
# 判断「说得对不对」需要领域知识；判断「有没有资格下这个结论」不需要。
# 只要一句断言拿不出对应证据，它就不许上线——这条规则不依赖任何人的知识。
SOURCE_ATTRIBUTION = re.compile(
    r"来源|文章|文中|报道|原文|据.{0,8}(?:称|报道|显示|表示)|"
    r"官方(?:公告|声明|页面|回应)|标题|作者|记者")

# 依据→领域词（与 audit_reports 的判据同源，用于发现「依据说 A、解读说 B」）
MODALITY = {
    "video": ("video", "text-to-video", "视频", "影片"),
    "image": ("image", "text-to-image", "图像", "图片", "绘图"),
    "audio": ("audio", "speech", "语音", "音频", "tts", "asr"),
    "text": ("text-generation", "llm", "language-model", "语言模型", "文本生成"),
}


def modality_buckets(text):
    low = (text or "").lower()
    return {k for k, words in MODALITY.items() if any(w in low for w in words)}


def assertions_in(text):
    """拆出「断言型」句子：含否定/时间判断，且没有归属（不是在转述来源）。

    带「来源称/据报道」的句子属于转述，不算模型自己下的结论，放行。
    """
    out = []
    for sent in re.split(r"(?<=[。；;！!？?])", text or ""):
        s = sent.strip()
        if not s:
            continue
        if SOURCE_ATTRIBUTION.search(s):
            continue
        kind = "time" if TIME_CLAIM.search(s) else ("denial" if DENIAL_CLAIM.search(s) else "")
        if kind:
            out.append((kind, s))
    return out


# ─── 行业价值的「无源外推」检测 ────────────────────────────────
# 「智慧高速 → 车路云 → 路侧设备」这类链条不是从原文读出来的，是从行业先验补的。
# 它读起来最专业，也最难被发现，所以必须机械检查：行业判断里出现的实体/技术词，
# 原文没有，就不能当事实说。
DOMAIN_TERMS_PATH = os.path.join(BASE, "data", "sources", "domain_terms.json")
_DOMAIN_CFG = None
_UNSOURCED_INDUSTRY_NOTE = "原文未涉及对本行业的具体影响。"


def domain_terms():
    global _DOMAIN_CFG
    if _DOMAIN_CFG is None:
        try:
            with open(DOMAIN_TERMS_PATH, encoding="utf-8") as f:
                _DOMAIN_CFG = json.load(f) or {}
        except Exception as e:
            print("  行业词表读取失败（跳过外推检测）:", e)
            _DOMAIN_CFG = {}
    return _DOMAIN_CFG


def unsourced_terms(text, evidence):
    """文本里出现的行业实体/技术词，原文里没有的"""
    cfg = domain_terms()
    ev = (evidence or "").lower()
    hits = []
    for t in cfg.get("terms", []):
        if t.lower() in (text or "").lower() and t.lower() not in ev:
            if t not in hits:
                hits.append(t)
    # 大写缩写（V2X/RSU/BIM…）同样要在原文出现
    for m in re.finditer(r"([A-Z][A-Za-z0-9]{1,7})", text or ""):
        tok = m.group(1)
        if tok.lower() not in ev and tok not in hits:
            hits.append(tok)
    return hits


def ground_industry_use(item):
    """删掉行业价值里无源外推的句子。返回被删掉的词，供标注。

    逐句判定：句中出现原文没有的实体/技术词 → 整句删掉；
    删空就换成一句如实的「原文未涉及」，绝不留空、也绝不硬凑。
    """
    text = str(item.get("industry_use") or "")
    if not text:
        return []
    ev = item.get("description") or ""
    kept, removed = [], []
    for sent in re.split(r"(?<=[。；;！!？?])", text):
        s = sent.strip()
        if not s:
            continue
        bad = unsourced_terms(s, ev)
        if bad:
            removed.extend(x for x in bad if x not in removed)
            continue
        kept.append(s)
    if not removed:
        return []
    item["industry_use"] = "".join(kept).strip() or _UNSOURCED_INDUSTRY_NOTE
    item["industry_unsourced"] = removed
    return removed


# ─── 逐句出处核对 ───────────────────────────────────────────────
# 目标不是判「对不对」（需要领域知识），而是判「这句话在原文里有没有对应》——
# 后者不需要知识，可以机械做。
#
# 但校准结果很关键：中文改写天然低重叠。实测 155 句里，仅靠字符 n-gram 重合度，
# 能把 V2X 那句（0.06）抓到的阈值，会把 78% 的句子都判成无源——那是噪音。
# 所以判定用「锚点」：句中的具体实体/技术词/数字，原文一个都没有 → 才算无源。
# 重合度仍然算，用来展示「最接近的原文片段」，供人核对，但不单独用于判定。
_PROVENANCE_MIN_DESC = 60          # 原文短于这个字数，无从核对，直接无源


def _char_grams(s, n=2):
    t = re.sub(r"[\s\W_]+", "", (s or "").lower())
    return {t[i:i + n] for i in range(len(t) - n + 1)} if len(t) >= n else {t}


def _split_sentences(t):
    return [x.strip() for x in re.split(r"(?<=[。；;！!？?])", t or "") if x.strip()]


def _anchors(sent):
    """句中的具体锚点：行业词、大写缩写、数字、拉丁专名"""
    out = []
    for t in domain_terms().get("terms", []):
        if t.lower() in (sent or "").lower():
            out.append(t)
    for m in re.finditer(r"([A-Z][A-Za-z0-9]{1,9})", sent or ""):
        if m.group(1) not in out:
            out.append(m.group(1))
    # 数字不作为锚点：来源里是 29000，解读写「2.9 万」，字符串对不上；
    # 而且数字派生方式多样，硬比只会制造噪音。要抓的是实体/技术词。
    return out


def best_source_fragment(sent, evidence):
    """最接近的一句原文（仅用于展示，不参与判定）"""
    gs = _char_grams(sent)
    best, best_score = "", 0.0
    for src in _split_sentences(evidence):
        gsrc = _char_grams(src)
        if not gsrc:
            continue
        cov = len(gs & gsrc) / len(gs) if gs else 0.0
        if cov > best_score:
            best, best_score = src, cov
    return best, round(best_score, 2)


def sentence_provenance(sent, evidence, extra=""):
    """单句核对：sourced / unsourced / unknown + 缺失锚点 + 最接近的原文片段。

    extra 是同一条目的结构化字段（如 GitHub 星数、HF 下载量）——数字锚点要在
    这里也能找到，否则「热度 2.9 万星」这种正确陈述会被误判无源。
    """
    ev = (evidence or "").strip()
    pool = (ev + " " + (extra or "")).lower()
    if len(ev) < _PROVENANCE_MIN_DESC:
        return {"level": "unsourced", "missing": [], "coverage": 0.0,
                "fragment": "", "why": "原文过短或缺失，无从核对"}
    anchors = _anchors(sent)
    missing = [a for a in anchors if a.lower() not in pool]
    frag, cov = best_source_fragment(sent, ev)
    if anchors and len(missing) == len(anchors):
        return {"level": "unsourced", "missing": missing[:4], "coverage": cov,
                "fragment": frag[:80], "why": "句中的具体名词原文均未出现"}
    return {"level": "sourced", "missing": missing[:4], "coverage": cov,
            "fragment": frag[:80], "why": ""}


# 历史条目的标记文案：说清「为什么不可信」，因为它是 AI 拿旧知识下的判断
UNVERIFIED_LABEL = "AI 基于旧知识的判断，未经核验"


def claim_label(sentence):
    """给用户看的一行：既指出问题性质，也把原句摆出来"""
    return "%s：「%s」" % (UNVERIFIED_LABEL, (sentence or "").strip())


def unsupported_assertions(item):
    """没有任何证据支撑的断言：既无 official 核验，也没有来源归属。

    新报告里这些句子已经被删掉，这里返回空；历史报告拿来打标记。
    """
    if item.get("verify_status") == "found":
        return []
    text = " ".join(str(item.get(k) or "") for k in CLAIM_FIELDS)
    return assertions_in(text)


def modality_conflict(item):
    """依据说的类别与解读说的类别完全对不上（Sulphur-3 就是这一类）。

    返回 (依据类别, 解读类别) 或 None。只在两边都有词且互不相交时判定冲突。
    """
    ev = modality_buckets(item.get("description"))
    gen = modality_buckets(" ".join(str(item.get(k) or "")
                                    for k in ("brief", "what", "capability", "assessment")))
    if ev and gen and not (ev & gen):
        return sorted(ev), sorted(gen)
    return None


def apply_claim_guards(analyzed, cap=VERIFY_MAX_ITEMS):
    """生成后过一遍：删时间类判断、核验存在性否定、给每条标置信度。

    置信度：依据充分且无否定断言 = high；核验到证据 = medium；
            薄依据或核验不到 = low。
    """
    stats = {"time": 0, "denial": 0, "verified": 0, "unverified": 0,
             "conflict": 0, "leftover": 0, "industry": 0}
    verified_budget = cap
    guard_deadline = time.time() + 60       # 整批核验总预算，超了就当「未能核实」
    for a in analyzed:
        joined = " ".join(str(a.get(k) or "") for k in CLAIM_FIELDS)
        thin = a.get("evidence_thin") is True
        had_time = bool(TIME_CLAIM.search(joined))
        had_denial = bool(DENIAL_CLAIM.search(joined))

        if had_time:
            stats["time"] += 1
            for k in CLAIM_FIELDS:
                if a.get(k):
                    a[k] = _strip_time_claims(a[k])
            # 注意：不再重算 had_denial。同一句里既有时间判断又有「未发布」时，
            # 时间规则会整句删掉——但那条否定断言仍然必须核验、必须交代，
            # 否则就成了「悄悄删掉」，用户永远不知道有过这个说法。

        if had_denial:
            stats["denial"] += 1
            result = {"status": "disabled" if not VERIFY_ENABLED else "unchecked",
                      "evidence": "", "source": ""}
            if VERIFY_ENABLED and verified_budget > 0 and time.time() < guard_deadline:
                verified_budget -= 1
                try:
                    result = verify_item(a)
                except Exception:
                    result = {"status": "unchecked", "evidence": "", "source": ""}
            status = result.get("status", "unmapped")
            if status == "found":
                stats["verified"] += 1
                host = urllib.parse.urlparse(result["source"]).netloc.replace("www.", "")
                strength = result.get("strength") or "page_html"
                origin = result.get("origin") or "probe"
                a["verify_strength"] = strength
                # 只有「来源表里写死的地址」才配叫 verify_source；
                # 按模板拼出来的试验地址单独记，绝不冒充找到的证据
                if origin == "map":
                    a["verify_source"] = result["source"]
                    where = host
                else:
                    a["verify_probe_url"] = result["source"]
                    where = "%s（地址按官方路径模板推导后实测打开，非搜索引擎返回）" % host
                if strength == "page_text":
                    note = ("核验：官方页面正文中读到「%s」，见 %s。"
                            % (result["evidence"], where))
                elif strength == "search_title":
                    note = ("核验：搜索引擎返回官方同名页面「%s」（未读页面正文），见 %s。"
                            % (result["evidence"], where))
                else:
                    note = ("核验：官方页面可访问且页面源中出现「%s」，"
                            "但未读到正文段落；见 %s。" % (result["evidence"], where))
            else:
                stats["unverified"] += 1
                if status == "disabled":
                    note = ("核验：联网核验已关闭，未核实；本条超出模型知识范围，"
                            "不能据此认定未发布。")
                elif status == "none":
                    note = ("核验：已查 %s 个官方页面，未找到相关页面（未能核实）；"
                            "本条超出模型知识范围，找不到只能说明没找到，不能据此认定未发布。"
                            % (result.get("checked") or 1))
                elif status == "unchecked":
                    note = ("核验：取页失败，未能核实；本条超出模型知识范围，"
                            "不能据此认定未发布。")
                else:
                    note = ("核验：该厂商未收录于官方来源表，未能核实；"
                            "本条超出模型知识范围。")
            for k in CLAIM_FIELDS:
                if a.get(k):
                    a[k], _ = _strip_denial_sentences(a[k])
            a["verify_note"] = note
            a["verify_status"] = status
            base = str(a.get("assessment") or "").rstrip("。 ，,；;、. ")
            a["assessment"] = (base + "。" + note) if base else note

        # 行业价值不能凭空外推：原文没有的实体/技术词，整句删掉
        removed_terms = ground_industry_use(a)
        if removed_terms:
            stats["industry"] += 1
            note = ("行业判断缺少原文依据，已移除：%s。"
                    % "、".join(removed_terms[:4]))
            base = str(a.get("assessment") or "").rstrip("。 ，,；;、. ")
            a["assessment"] = (base + "。" + note) if base else note

        # 依据说 A、解读说 B：Sulphur-3（text-to-video 被写成文本模型）就是这一类
        conflict = modality_conflict(a)
        if conflict:
            stats["conflict"] += 1
            a["claim_conflict"] = {"evidence": conflict[0], "generated": conflict[1]}
            note = ("依据指向 %s，本条解读写成了 %s，与来源不一致；已标注、未采信。"
                    % ("/".join(conflict[0]), "/".join(conflict[1])))
            base = str(a.get("assessment") or "").rstrip("。 ，,；;、. ")
            a["assessment"] = (base + "。" + note) if base else note

        # 只删不补等于「沉默」：描述类字段删空时，用来源原文兜一句。
        # 只补 brief/what——capability 与 industry_use 是薄依据下明确不生成的，
        # 拿来源标签回填等于把「任务: text-to-video」当成能力。
        for k in ("brief", "what"):
            if str(a.get(k) or "").strip():
                continue
            src = str(a.get("description") or "").strip()
            if src:
                a[k] = src.split("。")[0][:80]
        # 评估被删空时给一句如实的交代
        if not str(a.get("assessment") or "").strip():
            a["assessment"] = ("原评估含基于模型旧知识的时间判断，已移除；"
                               "本条不作额外判断。")
        else:
            a["assessment"] = re.sub(r"[；;，,、]\s*$", "。",
                                     str(a["assessment"]).strip())
        # 最后一道自检：跑完还剩下没有证据的断言，就明确标记，绝不静默上线
        leftover = unsupported_assertions(a)
        if leftover:
            stats["leftover"] += 1
            a["claim_unverified"] = [s for _, s in leftover[:3]]

        verified = a.get("verify_status") == "found"
        if (thin or (had_denial and not verified) or leftover or conflict
                or removed_terms):
            a["confidence"] = "low"
        elif had_time or had_denial:
            a["confidence"] = "medium"
        else:
            a["confidence"] = "high"
    return stats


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


def _scorer_payload(cfg, system, user):
    """按 provider 拼 payload：Kimi 支持 reasoning_effort，DeepSeek 不带未知字段。"""
    payload = {"model": cfg["model"],
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": user}]}
    if cfg["provider"] == "kimi":
        payload["reasoning_effort"] = "low"
    return payload


def call_scorer_score(items, date_str="", retries=2):
    """importance 评分（DeepSeek 或 Kimi，由 scorer_config() 决定）"""
    cfg = scorer_config()
    if not cfg:
        return None
    payload = _scorer_payload(cfg, _with_date(KIMI_SCORE_PROMPT, date_str),
                              "请评分以下资讯：\n" + json.dumps(items, ensure_ascii=False))
    return _post_json(cfg["url"], cfg["key"], payload, label=cfg["label"])


def call_scorer_synthesis(items, date_str, retries=2):
    """今日总结（DeepSeek 或 Kimi）"""
    cfg = scorer_config()
    if not cfg:
        return None
    payload = {"model": cfg["model"],
               "messages": [{"role": "user", "content":
                             SYNTHESIS_PROMPT.format(date=date_str, count=len(items))
                             + "\n\n【今日资讯清单】\n"
                             + json.dumps(items, ensure_ascii=False)}]}
    if cfg["provider"] == "kimi":
        payload["reasoning_effort"] = "low"
    return _post_json(cfg["url"], cfg["key"], payload, label=cfg["label"])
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


def _call_scorer_full(items, date_str="", retries=2):
    """全量解读（仅 fallback：没有 Qwen 时）"""
    cfg = scorer_config()
    if not cfg:
        return None
    payload = _scorer_payload(cfg, _with_date(_KIMI_FULL_PROMPT, date_str),
                              "请解读以下资讯：\n" + json.dumps(items, ensure_ascii=False))
    return _post_json(cfg["url"], cfg["key"], payload, label=cfg["label"])


def main():
    has_qwen = bool(QWEN_API_KEY)
    SCORER = scorer_config()
    has_scorer = SCORER is not None

    llm_usage = None
    _CALLS.clear()          # 同一进程可能多次调用 main（A/B、测试），每次从零计
    if not has_qwen and not has_scorer:
        print("未设置 DEEPSEEK_API_KEY / MOONSHOT_API_KEY，跳过 AI 解读，生成纯榜单报告")
        analyzed = None
        summary = None
    else:
        with open(RAW, encoding="utf-8") as _f:
            raw = json.load(_f)
        date_str = raw["fetched_at"][:10]
        items = [{"title": i["title"], "url": i["url"], "source": i["source"],
                  "description": i.get("description", ""), "extra": i.get("extra", "")}
                 for i in raw["items"]]

        analyzed = None
        # 依据厚薄索引：薄的一次性算出来，两个分支（Qwen / Kimi 兜底）共用
        thin_urls, thin_titles = thin_index(items)
        thin_items = [it for it in items if is_thin_evidence(it.get("description"))]
        suf_items = [it for it in items if not is_thin_evidence(it.get("description"))]

        src_by_url = {i.get("url", ""): i for i in items if i.get("url")}
        src_by_title = {i["title"]: i for i in items}

        def _attach_evidence(an):
            """把来源描述挂到解读上：后面的冲突检测与薄依据判定都要用"""
            for a in an or []:
                src = src_by_url.get(a.get("url", "")) or src_by_title.get(a.get("title"), {})
                a["description"] = (src.get("description") or "").strip()

        def _enforce(an):
            """物理约束：薄依据清空行业价值/能力；否定性断言先核验再处置。

            两条生成路径（Qwen / Kimi 兜底）共用，避免只堵一边。
            """
            if not an:
                return
            _attach_evidence(an)
            n = apply_thin_evidence(an, thin_urls, thin_titles)
            if n:
                print(f"  依据过薄 {n} 条：已清空行业价值/能力，并删除场景举例")
            try:
                st = apply_claim_guards(an)
                if st["time"] or st["denial"]:
                    print(f"  否定断言：时间类 {st['time']} 条已删除；"
                          f"存在性否定 {st['denial']} 条"
                          f"（核验到 {st['verified']} / 未核实 {st['unverified']}）")
            except Exception as e:
                print("  否定断言检查失败（不阻塞出报）:", e)

        if has_qwen:
            # Step 1: DeepSeek 生成摘要字段（不含 importance）
            print("Step 1: DeepSeek 生成摘要...")
            chunk = 18
            qwen_results = []
            # 依据充分：提示词与请求体保持原样，不改一个字
            for i in range(0, len(suf_items), chunk):
                part = call_qwen_summary(suf_items[i:i + chunk], date_str)
                if part:
                    qwen_results.extend(part)
                else:
                    print(f"  第 {i // chunk + 1} 批 Qwen 摘要失败")
            # 依据过薄：换成不请求 industry_use / capability 的提示词
            if thin_items:
                print(f"  依据过薄 {len(thin_items)} 条，走受限提示词")
                for i in range(0, len(thin_items), chunk):
                    part = call_qwen_summary_thin(thin_items[i:i + chunk], date_str)
                    if part:
                        qwen_results.extend(part)
                    else:
                        print(f"  薄依据第 {i // chunk + 1} 批 Qwen 摘要失败")
            if qwen_results:
                print(f"  摘要生成完成 {len(qwen_results)} 条")
                analyzed = _merge_in_input_order(items, qwen_results)
                _enforce(analyzed)
            else:
                analyzed = None

        if has_scorer and analyzed:
            # Step 2: Kimi 评分 importance + maturity
            print("Step 2: %s 评分 importance + maturity..."
                  % (SCORER or {}).get("provider", "kimi"))
            score_items = [{"title": a["title"], "url": a.get("url", ""),
                            "source": a.get("source", ""),
                            "brief": a.get("brief", ""),
                            "what": a.get("what", "")}
                           for a in analyzed]
            scores = call_scorer_score(score_items, date_str)
            if scores:
                # 双层对齐：url 精确匹配优先，title 兜底（防 LLM 改写标题导致错配）
                score_by_url = {s.get("url", ""): s for s in scores if s.get("url")}
                score_by_title = {s["title"]: s for s in scores}
                for a in analyzed:
                    hit = score_by_url.get(a.get("url", "")) or score_by_title.get(a["title"])
                    a["importance"] = hit.get("importance", 3) if hit else 3
                    a["maturity"] = hit.get("maturity", "B") if hit else "B"
                url_hits = sum(1 for a in analyzed if score_by_url.get(a.get("url", "")))
                print(f"  评分完成 {len(scores)} 条（url 匹配 {url_hits}/{len(analyzed)}）")
            else:
                print("  Kimi 评分失败，使用默认 importance=3, maturity=B")
                for a in analyzed:
                    a.setdefault("importance", 3)
                    a.setdefault("maturity", "B")
        elif has_scorer and not analyzed:
            # 无 Qwen 时，Kimi 做全量解读（兼容旧逻辑）
            print("Step 1 (fallback): Kimi 全量解读...")
            chunk = 18
            kimi_results = []
            for i in range(0, len(items), chunk):
                part = _call_scorer_full(items[i:i + chunk], date_str)
                if part:
                    kimi_results.extend(part)
                else:
                    print(f"  第 {i // chunk + 1} 批 Kimi 全量解读失败")
            analyzed = kimi_results if kimi_results else None
            _enforce(analyzed)


        if analyzed:
            brief_items = [{"title": a.get("title"), "source": a.get("source"),
                            "brief": a.get("brief", ""), "importance": a.get("importance", 3)}
                           for a in analyzed]
            summary = call_scorer_synthesis(brief_items, raw["fetched_at"][:10])
        else:
            summary = None

        # 用量日志必须在「综合」之后：它才是最大的一笔调用
        u = usage_summary()
        for role, st in sorted(u["by_role"].items()):
            print("用量 %-8s calls=%d in=%d out=%d reasoning=%d cached=%d"
                  % (role, st["calls"], st["in"], st["out"],
                     st["reasoning"], st["cached"]))
        print("用量合计 calls=%d in=%d out=%d reasoning=%d"
              % (u["totals"]["calls"], u["totals"]["in"],
                 u["totals"]["out"], u["totals"]["reasoning"]))
        llm_usage = u

    with open(RAW, encoding="utf-8") as _f:
        raw = json.load(_f)
    date_str = raw["fetched_at"][:10]
    os.makedirs(OUT_DIR, exist_ok=True)

    # pipeline 版本标记：用于 Phase 3 就绪度检测区分不同评分架构的数据
    if has_qwen and analyzed:
        pipeline_ver = "split"      # 方案C: Qwen摘要 + Kimi评分
    elif has_scorer and analyzed:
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
                  "summary": summary, "items": analyzed,
                  "llm_usage": llm_usage}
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
