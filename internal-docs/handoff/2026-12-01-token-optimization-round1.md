# 交接 · token 优化专项第一轮（2026-12-01）

## 当前进展
- P0 机制清单：日报 100% 跑在 GitHub Actions（Qwen/Kimi 外部 API），本机无计划任务/常驻脚本；607.5M 归因本 workdir 的 Cindy 开发会话（待账单拆 cacheRead 金额定论）。见 `docs/执行机制清单-2026-11-29.md`
- P0 计量仪表：`scripts/usage_ledger.py` + `docs/usage.tsv`，summarize/make_digest 埋点，CI 自动回流——**已见生产真实行**（commit dcd6ab1/758be4d）
- A1 分层瘦身：CLAUDE.md 25,880B→4,063B，细则原文入 docs/rules/01-07（commit 1ccd56e，验收在方案文档附录）
- A2 轮转纪律：docs/rules/08 + 指路表（commit d167ca0；交接目录因 .gitignore 用 docs/handoff/）
- A3 空转收敛：8 workflow 加 concurrency、pr-check 仅 PR 触发（commit f55c14e；记录 217a7cd）
- 全部已 push origin/main；test.sh 42/42

## 未竟事项
- 账单交叉验证：等供应商账单拆出 cacheRead/新输入/输出金额，回填 usage_ledger.PRICES 并修正 A1 节省估算（若 cacheRead 占比高则轮转纪律收益兑现）
- 每周从 Cindy 用量面板抄本 workdir 累计值，作为 cindy-agent 行记入 docs/usage.tsv（抽样法见执行机制清单 §四）
- A4（账本汇总进 Actions Summary）/A5（test_qwen_compare 埋点或退役）/A6（Supabase 同步）未批未动
- Luxx-PC 离线，其上调度器未核实

## 下一步（接手者开工序）
1. 读 cindy_memory 的 MEMORY.md 索引 → 本文件 → `docs/优化方案-2026-11-29.md` 附录
2. 首查 `docs/usage.tsv` 新增 CI 行与成本走势；观察 A3 后 PR Check run 数是否下降
3. 用户点头后做 A4/A5（各自单 commit，红线：不碰生成逻辑、可回滚）
