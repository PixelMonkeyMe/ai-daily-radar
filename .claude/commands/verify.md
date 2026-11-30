# /verify — 内容正确性排查与防御

**何时用**：用户指出日报内容与事实不符（模型编造、断言错误、时间判断错误），或审计发现 P0 矛盾。

---

## 核心原则（一句话）

> **判断"对不对"需要领域知识；判断"有没有资格下这个结论"不需要。**

系统只需检查："你写了『未发布』，依据里有对应证据吗？"——没有就拦。
不需要任何人（或模型）知道那件事是真是假。

---

## 五步

### 1. 复现
定位具体条目，从 `data/reports/<date>.json` 取出该条，看落盘的依据：

```bash
python -c "import json;d=json.load(open('data/reports/2026-11-29.json'));[print(i.get('title'),'|',i.get('description'),'|',i.get('grounded'),'|',i.get('confidence')) for i in d['items'] if '关键词' in str(i.get('title'))]"
```

三个字段的含义：
- `description`：当时喂给模型的原文依据（为空 = 无依据）
- `grounded`：依据是否有效（`False` 表示是退化兜底或空）
- `confidence`：high / medium / low；**历史报告没有这个字段**

### 2. 补依据（不是重跑 LLM）
```bash
python scripts/fetch_grounding.py <url>
```
官方 API 优先（GitHub / HF / HN），无 API 时抓正文首段。

### 3. 判定类型

| 类型 | 特征 | 处理 |
|---|---|---|
| **编造** | 依据说的类别 ≠ 内容说的类别 | 补依据，让它有东西可依 |
| **遗漏** | 内容是依据的真子集（源写"图文"，只说了"文本"） | 补信息即可，不必重写 |
| **无证据否定** | 写了"未发布 / 不存在 / 是假的" | 核验或改措辞 |
| **时间判断** | "时间戳(2026年)异常" | **直接删**，连同后面的结论 |

### 4. 核验（确定性，不走搜索）
查 `data/sources/official_map.json` → 取该厂商官方 URL → 抓 HTML → **连续短语匹配**实体名。

三个结果，措辞必须区分：
- `found` → "官方已发布，见 <域名>（命中「xxx」）"
- `none` → "已查 N 个官方页面，未找到（未能核实）"
- `unmapped` → "该厂商未收录，未能核实"

**任何情况下都不输出"未发布"。找不到只能说明没找到。**

### 5. 防御（不靠 prompt 劝说）
- 生成层：薄依据时请求字段里**根本没有** `industry_use` / `capability`
- 兜底层：拿到返回后强制清空
- 展示层：`confidence` 外显 + 无依据时标「AI 推测」

---

## 已有工具

| 脚本/工作流 | 用途 |
|---|---|
| `scripts/fetch_grounding.py` | 按 url 取官方依据 |
| `scripts/audit_reports.py` | 批量审计（`--all` / `--urls` / 期数） |
| `scripts/pull_favorites.py` | 拉 Supabase 收藏清单 |
| `.github/workflows/audit.yml` | 手动触发审计，结果开 Issue |
| `data/sources/official_map.json` | 厂商 → 官方来源映射 |

**本机连不上 huggingface.co / deepmind.google（HTTP 000）。HF 与官方站核验只能在 Actions 里做。**

---

## 硬约束

1. **URL 绝对不能变** —— 备注存在 Supabase `favorites.context_note`，按 url 关联
2. **核验只能证实，不能证伪** —— 找不到 ≠ 不存在
3. **不碰数据库、不碰 favorites 表**
4. **不改历史 JSON** —— 历史问题靠标记（`confidence` 缺失 + 危险断言 → 卡片标「未经核验」），不重写内容

---

## 不要做

- ❌ 全量重写历史内容（浪费 token，且无法验证）
- ❌ 用模型自身知识当证据（它的训练截止早于我们的数据，会把新东西全判成假的）
- ❌ 用搜索引擎结果冒充官方确认（拿搜索结果标题当"已核验"是伪造证据）
- ❌ 把"炒作/夸大"这类合理观点批判一刀切删掉（那是有效判断）

---

## 踩过的坑（按时间）

1. `fetch_sources.py` 抓了 description，但 `summarize.py` 落盘时丢掉 → 依据无法回溯
2. HF 兜底 `f"任务: {pipeline_tag or '通用'}"` —— "通用"零信息却让 grounded 判 true，把幻觉伪装成有依据
3. 审计第一版拿源和自己比，`conflict` 恒为 0
4. 审计第二版把"遗漏"和"编造"混为一档
5. 散词匹配会让「Gemini 9 Quantum」这种假产品在索引页上凑出两个词 → 改成连续短语
6. 抓页面抓到 arXivLabs 站务介绍当论文摘要 → 加 BOILERPLATE 过滤
7. 法律声明/纯 URL 卡片被当成模型描述 → 剥完不足 30 字就判薄，不凑数
8. **输入不完整却先加固输出**：一直花力气做核验、置信度、后置删除，却没发现单条解读的 prompt 里根本没有「今天是几号」——模型拿训练截止当现在，看到 2026 年就判「未来日期、数据异常」。加一行日期就让 3 条时间错误彻底不产生。
   **顺序铁律：先确认该给的信息给了没有，再考虑给输出加防线。** 输入缺一块，后面所有加固都只是在擦屁股。
