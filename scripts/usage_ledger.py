"""机读用量账本：把每次 LLM 调用的 token 用量追加写入 docs/usage.tsv。

设计原则：
- 只记录，不参与任何生成逻辑；写入失败绝不影响日报产出（整体 try/except 吞掉）。
- 列固定：date, runner, model, tokens_in, tokens_out, cache_read, cost_usd, notes
- cache_read 对 CI 外部 API 恒为 0（Qwen/Kimi 兼容接口无缓存计费概念）。
- 价格表 PRICES 为估算单价（USD / 1M tokens），仅供趋势参考；
  真实结算金额以供应商账单为准，对账后回填修正。

用法：
    from usage_ledger import log_usage
    log_usage("qwen3.7-plus", 1234, 567, runner="gh-actions-daily", notes="summarize")
"""
import csv
import json
import os
from datetime import date, datetime

# 列顺序即表头，勿改（监督方按此解析）
COLUMNS = ["date", "runner", "model", "tokens_in", "tokens_out",
           "cache_read", "cost_usd", "notes"]

# 估算单价（USD / 1M tokens）：{model: (in_price, out_price)}
# 2026-11-29 按公开定价粗估，待与账单对账后回填真实值
PRICES = {
    "qwen-plus": (0.10, 0.20),
    # 2026-12-03 迁移（阿里云公告 118917）：qwen3.7-plus 暂按 qwen-plus 同档粗估，待对账回填
    "qwen3.7-plus": (0.10, 0.20),
    "kimi-k2.6": (0.60, 2.50),
    # 2026-12-03 迁移（Kimi K2 系列 12 月底下线）：k3.1-pro 标准档估价。
    # 批文给出的 ¥7.8/¥52 按约 6.7 汇率折成 USD 粗估（批文数字未独立核到，官方价格表为 JS 渲染）；
    # Batch API 6 折未启用（需重构为文件上传+轮询），启用后本档再下调 40%。待对账回填。
    "kimi-k3.1-pro": (1.16, 7.76),
    # 2026-12-10 降本迁移：官方价 ¥0.8/¥2.7 每百万，按 6.7 汇率折算 USD
    "qwen3.8-flash": (0.12, 0.40),
    # deepseek-flash：用户尚未提供单价，先按 0 记（cost 列为 0 表示「未定价」，
    # 对账时按账单回填本行即可，历史行不受影响）
    "deepseek-flash": (0.0, 0.0),
}

def _ledger_path():
    # 仓库根 = scripts/ 的上一级；可用 USAGE_LEDGER_PATH 覆盖（测试/CI）
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.environ.get("USAGE_LEDGER_PATH") or os.path.join(root, "docs", "usage.tsv")

def _estimate_cost(model, tokens_in, tokens_out):
    p = PRICES.get(model)
    if not p:
        return ""
    return f"{(tokens_in * p[0] + tokens_out * p[1]) / 1_000_000:.4f}"

def log_usage(model, tokens_in, tokens_out, runner="unknown", cache_read=0, notes=""):
    """追加一行用量。任何异常都吞掉，保证不影响主流程。"""
    try:
        path = _ledger_path()
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        new_file = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f, delimiter="\t", lineterminator="\n")
            if new_file:
                w.writerow(COLUMNS)
            w.writerow([
                date.today().isoformat(), runner, model,
                int(tokens_in or 0), int(tokens_out or 0), int(cache_read or 0),
                _estimate_cost(model, int(tokens_in or 0), int(tokens_out or 0)),
                notes,
            ])
    except Exception as e:  # 计量绝不能拖垮日报
        print(f"[usage_ledger] 写入失败（已忽略）: {e}")

def summarize_file(path=None):
    """读账本做汇总（供 CI 日志/人工核对用）。"""
    path = path or _ledger_path()
    if not os.path.exists(path):
        return None
    rows = list(csv.DictReader(open(path, encoding="utf-8"), delimiter="\t"))
    out = {"rows": len(rows), "by_runner": {}, "by_model": {}}
    for r in rows:
        for key, bucket in (("runner", "by_runner"), ("model", "by_model")):
            g = out[bucket].setdefault(r[key], {"in": 0, "out": 0, "cost": 0.0})
            g["in"] += int(r["tokens_in"] or 0)
            g["out"] += int(r["tokens_out"] or 0)
            try:
                g["cost"] += float(r["cost_usd"] or 0)
            except ValueError:
                pass
    return out

if __name__ == "__main__":
    s = summarize_file()
    print(json.dumps(s, ensure_ascii=False, indent=2) if s else "账本不存在")
