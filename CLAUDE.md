# AI 日报雷达 - Claude Code 项目规则（核心索引版）

> **规则版本**：2026-12-01（A1 分层瘦身 2026-11-29 → A2 会话轮转纪律 2026-12-01；细则在 `docs/rules/`，本文件只留身份、铁律、指路表）
> **通用规则来源**：`~/.claude/workflow-template.md`（v1.0）。**项目架构细节**：`.claude/workspace/ARCHITECTURE.md`（本地，不入库）。**视觉规范**：`DESIGN.md`。
> **项目身份**：每天汇聚 GitHub 趋势 / HN AI 热帖 / HF 热门模型 / 国内 AI 新闻 → Python 脚本生成静态站（GitHub Pages）+ Supabase（收藏/持久化）+ 邮件推送。日报生产 100% 在 GitHub Actions（Qwen/Kimi 外部 API，不耗本会话 token）。本文件只放执行规则；细则按需读 `docs/rules/`。

## 📌 指路表（先查再干活）

| 什么情况 | 开工前必读 |
|---|---|
| 任何新需求 / 开发 / 评审 | `docs/rules/02-workflow.md`（九步流程+角色+辩论+防退化+内容正确性/verify） |
| 修 bug | `docs/rules/01-engineering-basics.md`（5-Why / 数据流 / 影响分析 / 缓存版本号 / 提交自检 / 会话记忆） |
| 改 UI / 出测试报告 | `docs/rules/06-qa-visual.md`（六条视觉防线 + 铁律原文） |
| 有任何改动副作用风险评估 | `docs/rules/05-impact-baseline.md`（影响面矩阵 + 历史功能基线 17 项） |
| 涉及用户输入 / 数据存储 / 外链 / 无障碍 / 性能 / 安全 | `docs/rules/03-checklists.md`（DOUBT / ocr 自查 / 安全 / WCAG / CWV / 可迁移性） |
| 用 agent-browser 做 QA 实测 | `docs/rules/04-agent-browser.md`（能力边界、强制场景、红线） |
| 用户负面反馈入账 / 复盘归因 / RSI 预算与审批档 | `docs/rules/07-rsi.md` |
| 接新任务前 / 会话变长时 | `docs/rules/08-session-rotation.md`（上下文≳40% 换会话 + 换前落 docs/handoff/ 交接）|
| 历史 PRD / 归档 | `docs/archive/`、`.claude/workspace/` |

## ⚡ 铁律（每次必守，细则见指路表）

1. **影响面评估优先（最高优先级）**：任何新需求/改动，先评估对全部历史功能的影响，再按矩阵测试；禁止只测改动点（矩阵与 17 项基线 → `docs/rules/05`）
2. **禁止跳过 Workflow**：需求挖掘→影响面→辩论→实测→裁决九步（→ `docs/rules/02`）
3. **六条禁止事项**：跳流程 / 头痛医头 / 只写不读 / 不做影响分析 / 只测改动点 / 工具代替思考（→ `docs/rules/01`、`docs/rules/04`）
4. **前端缓存**：改 docs/*.js 必须同步升级 fav-core.js 的 APP_VERSION；版本号同步 index.html/相关页/build_site.py（→ `docs/rules/01`）
5. **实测红线**：JS 改动 test.sh 查不出运行时问题，必须浏览器实测；凡云端写入 curl 验证实际落库；agent-browser 通过 ≠ 功能已验证（→ `docs/rules/04`、`docs/rules/06`）
6. **决策点第一问**永远是信息形态/方案框架，确认后才谈细节参数（→ `docs/rules/02`）
7. **会话记忆闭环**：开始读 cindy_memory 索引，结束把决策理由与新坑写回（含 Why 与 How to apply）（→ `docs/rules/01` 规则 8）
8. **RSI 强制入账**：用户任何负面反馈，当轮写入 memory feedback，不得攒批（→ `docs/rules/07`）
9. **安全**：无硬编码密钥、service key 永不进前端、权限校验在 RLS 服务端（清单 → `docs/rules/03`）
10. **内容正确性**：日报事实类改动走 verify（`scripts/fetch_grounding.py` / `audit_reports.py`，核验只能在 Actions）（→ `docs/rules/02`）
11. **会话长度自查**：每个任务收尾时判断是否该切新会话。触发条件（任一）：① 已完成 3 个以上独立任务 ② 对话跨越 2 天以上 ③ 开始需要翻文档才能想起早期决策 ④ 用户问"之前那个……"。触发即主动提示 + 跑 `/handoff` 生成交接文档，**不要等上下文被压缩**（压缩后细节不可恢复）
12. **LLM 成本口径**：2026-12-18 起只用 `deepseek-flash`（解读 + 评分/总览/兜底，原 Qwen 摘要已改走 DeepSeek）；DeepSeek 只用 chat/completions，**不用** Search/Fetch/OCR（单独计费）；核算用 `scripts/cost_report.py`。
    ⚠️ 别假设「cron 08:00 北京 = DeepSeek 空闲价」：免费版调度实际推迟到下午甚至 22:41，多数落在高峰段（空闲窗口 00:30–08:30 北京）。`cost_report.py` 已改为读报告 `fetched_at` 按实际档计价，并附另一档数字，报价时说明按哪档算。

## 核心原则

**需求挖掘 → 影响面评估 → 多角色辩论 → 实测验证 → 用户裁决**

> 历史沿革：早期 ECC Skills 体系未实际安装，已停用，沿革见 ARCHITECTURE.md。

## 项目历史功能基线（速览，回归测试清单来源）

日报链路 / 首页当日展示 / 期次导航 / 收藏 / 备注 / 收藏夹页 / 时段 AI 分析 / 回顶按钮 / 登录认证 / digest 汇总 / 归档 / PDF 导出 / 相似条目 / 云端同步 / 邮件推送 / 移动端适配 / 无 JS 降级 —— 共 17 项，逐项验证点见 `docs/rules/05-impact-baseline.md`。新增功能同步入清单。
