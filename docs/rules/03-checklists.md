### 工程检查补充清单（2026-11-13 从 addyosmani/agent-skills 提炼）

> **来源与边界**：仅**参考**其 checklist 方法论（security / accessibility / performance / doubt-driven-development），
> **未安装该 skill 包**，不引入其 `/spec /plan /build /test /review /ship` 命令与 agent personas。
> 本项目 workflow（需求挖掘 → 影响面评估 → 多角色辩论 → 开发 → QA → Ship）**保持不变**。
> 这些清单是**现有流程的补充检查项**，不替代任何既有规则。

#### 一、自我质疑（DOUBT）——在跑测试之前做

> 补的正是"自己查自己"的盲区。来源：doubt-driven-development 的 CLAIM→EXTRACT→DOUBT→RECONCILE 流程。
> **执行时机**：编码完成、跑 QA 之前，用 2 分钟写下三行。

1. **CLAIM**：这次改动我声称做到了什么（一句话）
2. **EXTRACT**：这个声明依赖哪些前提（例：「事件能传到」依赖监听器已注册、「样式正常」依赖 CSS 已定义）
3. **DOUBT**：逐条问「如果这个前提是假的，会怎样？我怎么证明它是真的？」
4. **RECONCILE**：为每个可疑前提设计一个具体验证动作，写进 QA 清单
5. **STOP**：无法验证的前提，**如实告诉用户这不是已验证的**，不要含糊过关

**本项目实证**：三次 bug（黄底丢失＝依赖"CSS 已定义"未验证；保存无响应＝依赖"函数可访问"未验证；历史展示简陋＝依赖"渲染器统一"未验证）。

#### 二、代码审查工具自查（ocr delegate，零成本）

```bash
ocr delegate rule <本次改动的代码文件>    # 取规则清单，不调 LLM、无需 API key
```

**重点三条**（本项目实证命中真问题）：
- **innerHTML/XSS**：LLM 输出 / API 返回值 / 用户输入是否直接拼进 HTML（曾发现 2 处）
- **错误处理**：异步是否吞异常、异常信息是否直接拼接展示
- **死代码**：本次改动留下的未使用变量/函数

**规则需人工筛**：`var`（ES5 一致性决策）与 `==`（`text == null` 惯用法）不采纳；其余按项目判断。
**不装插件、不用 `ocr review` 自动模式**（与现有 workflow 冲突 + 需额外 API key）。

#### 二、安全检查清单（本项目适用项）

**每次涉及用户输入、数据存储、外部请求时逐项过**

- [ ] 无硬编码密钥（提交前：`git diff --cached -i -G'password|secret|api_key|token|service_key' --name-only`）
- [ ] 用户输入经过转义/白名单校验（现有基线：备注用 textContent / DOM 构建，禁 innerHTML 注入）
- [ ] `?date=` 等 URL 参数做格式白名单校验（当前实现：仅 `YYYY-MM-DD`，非法则回退最新）
- [ ] 外部链接：`href` 经协议白名单（仅 http/https），配 `rel="noopener"`
- [ ] 云端写操作依赖 RLS（已实测 favorites 表拦截匿名写；items 表待确认）
- [ ] 登出后清除本地敏感态（已实现：备注注入在 `!isLoggedIn()` 时全部移除）
- [ ] 前端暴露的 key 只能是 publishable/anon；service key 永不进前端
- [ ] 权限校验在服务端（RLS），不依赖前端隐藏按钮

#### 三、无障碍检查清单（WCAG 2.1 AA 基线）

**每次改 UI 时逐项过，可用 `agent-browser a11y` 辅助**

- [ ] 所有交互元素可 Tab 到达，焦点顺序符合视觉顺序
- [ ] **焦点可见**（`:focus-visible` 有 outline，不可 `outline:none`）
- [ ] 无键盘陷阱（可 Tab 离开任何组件）
- [ ] 弹窗打开时焦点进入、关闭后焦点归还
- [ ] 图标按钮有 `aria-label`（例：回到顶部按钮 `aria-label="回到顶部"`）
- [ ] 折叠控件有 `aria-expanded` + `aria-controls`（例：备注「展开全文」）
- [ ] 动态内容变化有 `aria-live` 播报（例：期次切换「已切换到 11 月 5 日」）
- [ ] 页面只有一个 `<h1>`，标题层级不跳级
- [ ] 正文对比度 ≥ 4.5:1，UI 元素 ≥ 3:1
- [ ] 隐藏元素退出 Tab 序（`display:none` 或 `inert`，不用仅 opacity:0）
- [ ] `<html lang="zh-CN">`、`<title>` 描述性

#### 四、性能检查清单（Core Web Vitals + 本项目关注点）

**每次改动影响首屏或页面体积时检查，可用 `agent-browser vitals` 取数**

| 指标 | 目标 | 本项目现状/关注点 |
|---|---|---|
| LCP | < 2.5s | 首页 SSR 当日内容，无阻塞脚本 |
| INP | < 200ms | 期次切换 fetch + innerHTML 替换，需保持轻 |
| CLS | < 0.1 | 需注意图片/骨架造成的布局跳动 |
| 首屏 HTML | ≤ 200KB | 当前 ~120KB（懒加载重构后） |
| 单期片段 | gzip ≤ 150KB | 当前完整卡片版 gzip ~17KB |
| 首屏 JS | ≤ 170KB gzip | fav-core ~30KB + fav-index + 第三方 CDN |
| 长列表 | 避免一次性渲染 | 已实现按需 fetch + 内存缓存 |

**禁止**：为性能优化引入打包器/新依赖而不先量化收益（measure-first）。

#### 五、可迁移性检查清单（2026-11-20，用户要求「换机不断」）

**任何新增的「状态 / 配置 / 依赖」必须先回答三问，答不上就不许落地：**

| # | 问题 | 反例（本项目真实情况） |
|---|---|---|
| ① | 这份状态存在哪：仓库 / 云端 / 本机？ | cindy_memory 在本机 `AppData\Roaming\Cindy` |
| ② | 换机后靠什么恢复？ | 记忆库没有重建路径，只能手搬 |
| ③ | 路径是否被硬编码或派生绑定？ | 记忆目录名由工作目录路径派生 |

**规则**：
- 只在本机、且**无法重建**的东西，必须在 PRD 里写明并附**手工迁移步骤**。
- 优先选「仓库内可重建」> 「云端托管」> 「本机 + 迁移文档」。
- 禁止把关键状态放进由绝对路径派生的命名空间（换用户/换目录即失联）。
- 产品代码内禁止硬编码绝对路径（当前全仓 0 处，保持）。

**换机时必须手搬的清单**（2026-11-20 盘点）：
1. `cindy_memory`：`%APPDATA%\Cindy\owners\<owner>\maker-memory\C--Users-<用户>-Desktop-ai-daily-radar\`（目录名与 `meta.json.absPath` 均由路径派生）
2. `.claude/workspace/`（ARCHITECTURE.md、历史 PRD、原型）
3. `~/.claude/workflow-template.md`
4. `.claude/settings*.json`
5. SSH key（remote 为 `git@github.com:...`）
6. 可重建：`npm install` + `npx playwright install chromium`、`pip install -r requirements.txt`

---
