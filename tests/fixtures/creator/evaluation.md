# 「03-覆盖率审查」Skill 评测报告

- **评测对象**：`Claude-Skills-通用模板-v2/03-覆盖率审查`
- **Skill 标识**：`coverage-gap-review`
- **评测日期**：2026-12-01
- **评测方式**：按 skill-creator 方法论执行——结构校验（quick_validate）+ 银行测试评分维度 + 三个脚本的实跑回归 + 边界用例测试
- **评测性质**：静态审查 + 脚本回归，**非多轮模型 Benchmark**
- **文件改动**：未修改被测 Skill 的任何文件；本报告为新增文件

---

## 一、总体结论

**结构合规通过**：`quick_validate.py` 返回 `Skill is valid!`（该脚本自身在 GBK 控制台需 `PYTHONUTF8=1`，非本 Skill 问题）。

**设计质量高**：四档判定、单一口径、六项落款、版本差异排除、缺失面不编数——这些是同类 Skill 中少见的硬约束，建议保留。

**当前状态不建议直接推广**：存在 2 个会直接毁掉交付物的 P0 缺陷（Windows 下统计脚本必崩、Word 导出残留 90 处 `**`），另有 5 个 P1 正确性/可复现问题。

### 评分（评估人静态判断，非 Benchmark 通过率）

| 维度（权重） | 得分 | 依据 |
|---|---:|---|
| 任务完成度/可用性 (15) | 11 | 流程完整、脚本齐全；但 stats.py 在目标平台崩溃、docx 格式破损 |
| 测试技术正确性 (25) | 20 | 四档+方向纪律+证据链很强；但关键列未解析、案例面解析缺位、❓ 口径有漏洞 |
| 覆盖与边界 (15) | 12 | 缺失面/版本差异/空编号兜底做得好；空 items 会输出 0%、部分空编号静默合并 |
| 银行业务正确性与可追溯 (20) | 16 | 原文引用 + 六项落款 + 高风险域适配；缺正文级数据保护条款、缺关键性分级 |
| 规范/安全/合规 (15) | 12 | 只读、无 PASS/FAIL、无数据外传；依赖声明与脱敏规则未写入 SKILL |
| 稳定性/可复现 (10) | 6 | examples + expected 是好基线；但回归文档自相矛盾、Windows 不可跑 |
| **合计** | **77/100** | **CONDITIONAL（70–84）** |

> 阈值参考 skill-creator 银行评分卡：PASS ≥85，CONDITIONAL 70–84，REJECT <70。
> 未发现关键失败项（敏感数据泄露、编造业务规则等），无否决项。

---

## 二、实测证据

| # | 测试 | 结果 |
|---|---|---|
| 1 | `quick_validate.py` 校验 Skill 结构 | ✅ `Skill is valid!`（需 `PYTHONUTF8=1`） |
| 2 | `parse_xlsx.py` 解析示例表 | ✅ 输出 7 条，编号 `'1'~'7'`，`_warnings` 为空 |
| 3 | `stats.py` 复算 `findings.json` | ❌ 不带 `PYTHONUTF8=1` 时崩溃，`stats.md/stats.json` 不会生成；带上后输出 `需规面 13 / 6 / 1 / 6 / 1 / 50.0%`，与 README 一致 |
| 4 | `md_to_docx.py` 转换示例报告 | ⚠️ 生成 6 张表，但正文残留 **90 处字面 `**`** |
| 5 | 边界：表头只有「测试点」列 | ⚠️ `title` 与 `intent` 同时映射该列，`intent` 变成标题副本 |
| 6 | 边界：预期值/步骤整列为空 | ⚠️ 脚本无感知，与 §2 第 0 步「关键列空值体检」脱节 |
| 7 | 边界：`items: []` 且未置 `na` | ⚠️ 输出 `基准项 0 / 覆盖率 0.0%`，违背「不编数」原则 |
| 8 | 边界：含无关 sheet「使用说明」 | ✅ 被跳过并给出警告（无编号列时） |

### 关键报错原文

```text
UnicodeEncodeError: 'gbk' codec can't encode character '✅' in position 6: illegal multibyte sequence
  File ".../stats.py", line 85, in main
    print("面\t基准项\t✅\t⚠️\t❌\t❓\t覆盖率")
```

> 该异常发生在写出任何结果文件之前，因此 Windows 默认终端下 `stats.py` 的产物（Markdown 速览表、stats.json）全部拿不到。

---

## 三、问题清单

### P0 — 阻断交付

#### P0-1 `stats.py` 在 Windows 中文控制台必崩
- **位置**：`scripts/stats.py:85`
- **现象**：打印含 ✅⚠️❌❓ 的表头时触发 `UnicodeEncodeError`。
- **影响**：目标环境即 Windows + 中文，覆盖率统计整体不可用；模型可能改用手算，导致与脚本口径分叉。
- **根因**：控制台输出含 emoji，Windows 默认 cp936 无法编码。

#### P0-2 Word 导出保留字面 `**`
- **位置**：`scripts/md_to_docx.py:82,148`（docstring 第 13 行也写明该限制）
- **现象**：实测 docx 正文有 90 处 `**`，而报告模板的「缺口问题/基准出处/受检现状…」全部依赖加粗标签。
- **影响**：最终交付的 Word 报告等同于半成品。
- **根因**：「够用即可」的 Markdown 子集与本 Skill 自己的输出契约不匹配。

### P1 — 影响正确性或可复现性

#### P1-3 关键列未解析，输入体检无法落地
- **位置**：`scripts/parse_xlsx.py:22-32`
- **现象**：§2 第 0 步要求检查「描述/预期值/步骤」空值并降判 ⚠️，但脚本只提取 `id/no/title/desc/intent/priority`；`预期值`、`步骤`、`正/反`、`前置条件` 均未映射，也不输出空值率。实测整列为空时零警告。

#### P1-4 基准面没有解析路径
- `parse_xlsx.py` 的同义词面向「受检要点」；验收案例常见的 `联调案例编号/场景/报文链路/预期/干系方/有效性` 对不上，§2 第 3 步只能临时写代码，跨次运行易漂移。
- 需规 `.pdf/.docx` 的抽取方式（表格是否保结构、扫描件是否 OCR）未说明。

#### P1-5 `❓` 的分母口径有逻辑漏洞
- **位置**：`SKILL.md:107-113`、`scripts/stats.py:27-28`
- **现象**：SKILL 把 ❓ 定义为「脑补 + 与基准冲突 + 版本存疑」，却统一「分母不含 ❓」，并解释成「❓ 是受检有、基准无」。
- **后果**：「与基准冲突」「版本存疑」对应的是真实基准能力项，被排除后覆盖率会虚高，违背「不编数」的初衷。
- **例外**：示例中的 C-07（需求未定义删除）属真越界，排除是对的；但不能一刀切。

#### P1-6 空 items 输出 0.0%
- **位置**：`scripts/stats.py:73-74`
- **现象**：`base == 0` 时 `score = 0.0`。若模型漏写 `na: true`，报告显示「0.0%」而非「不适用」。

#### P1-7「测试点」列双映射
- **位置**：`scripts/parse_xlsx.py:28,30`
- **现象**：`title` 与 `intent` 的同义词表都含「测试点」，只有该列时 `intent` 复制标题，污染覆盖意图判断。

### P2 — 一致性与可维护性

| # | 问题 | 位置 |
|---|---|---|
| 8 | 回归文档自相矛盾：README 说编号 `1~7`，示例报告写 `C-01~C-07`；脚本实际输出 `1~7` | `examples/README.md:25` vs `examples/expected/覆盖度审查报告_示例.md:11` |
| 9 | 触发词缺「覆盖率审查/覆盖率评审/覆盖缺口/漏测」；Skill 目录名就叫「覆盖率审查」，description 只写「覆盖度」 | `SKILL.md:4-8` |
| 10 | 无 `evals/evals.json`，examples 只能算回归样例，缺 `expectations` 断言，无法做启用 vs 基线对比 | 目录 |
| 11 | 无 `compatibility`、`version`，未声明 `python3 + openpyxl + python-docx` 及 PDF 抽取依赖 | `SKILL.md:1-9` |
| 12 | 数据保护条款只在 examples/README，SKILL 正文没有「报告/中间 json 不得含真实客户号、卡号、余额」 | `SKILL.md` |
| 13 | `parse_xlsx` 默认把 `*_subject.json` 写到输入目录，与「只读输入」体验冲突 | `parse_xlsx.py:138` |
| 14 | §2 第 8 步未明确「以 `stats.py` 输出为准」；§3 未说明「以模板为骨架」 | `SKILL.md:107,114` |
| 15 | 「完整审查」要求 需规+要点+用例，但 §1 受检输入允许只给其中之一，模式判定有歧义 | `SKILL.md:44-48` |
| 16 | `allowed-tools` 含 `Edit`，但 Skill 定位是只读审阅，属权限过宽 | `SKILL.md:9` |

---

## 四、修改建议（可直接执行）

### P0-1：stats.py 控制台编码
**改文件**：`scripts/stats.py` 顶部 + 打印处

```python
import sys
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
```

建议同时加 `--ascii` 开关：控制台用「已覆盖/部分/遗漏/待确认」纯文本，文件仍用 emoji。
**回归**：Windows 默认终端直接跑 README 第 2 步，必须生成 `stats.md` 且退出码 0。

### P0-2：md_to_docx 行内加粗
新增 `_add_rich(p, text)`，用 `re.split(r"(\*\*.+?\*\*)", text)` 逐段加粗，替换表格、列表、正文三处的 `add_run`；顺带去掉行内反引号。
**回归**：转出 docx 后断言全文 `'**'` 计数为 0。

### P1-3：补齐受检列与健康度
- `SYNONYMS` 增加 `steps/expected/polarity/precondition`；
- 每条输出包含这些字段，并新增 `_health`：各关键列空值数/占比，超过 30% 写 `_warnings`；
- SKILL §2 第 0 步改为「先看 `subject.json._health`」。
**回归**：示例表输出 7 条且 `expected` 非空；自造空预期表应出现警告。

### P1-4：基准面解析
新增 `scripts/parse_cases.py`（案例列同义词：案例ID/联调案例编号/场景/报文链路/预期/干系方/有效性），或给 `parse_xlsx.py` 加 `--mode case`；需规侧在 SKILL 写明 `pdftotext -layout` / `python-docx` 的兜底顺序，**表格抽不出时停止并说明，不得脑补**。

### P1-5：❓ 口径拆分
在 `findings.json` 的 item 增加 `scope: "baseline" | "extra"`：
- `extra`（受检有、基准无）→ 不进分母；
- `baseline`（与基准冲突/版本存疑）→ 进分母按 0 分或单列「待确认率」，不得直接排除。

SKILL 与 stats 注释同步改写；报告表头「❓ 越界」改为「❓ 待确认（含越界）」。

### P1-6：空分母
`base == 0` 时输出 `coverage: null, coverage_pct: "不适用（基准项为 0）"` 并 `sys.exit(2)` 提示检查 `na`，**不要打印 0.0%**。

### P1-7：消除双映射
把「测试点」从 `intent` 同义词中删除（保留在 `title`），或仅在 `title` 无匹配时才回退给 `intent`。

### P2：文档与元数据
- 统一示例编号：要么 `parse_xlsx` 输出 `C-01~C-07`，要么示例报告改成 `1~7`；
- description 补触发词：`覆盖率审查、覆盖率评审、覆盖缺口、漏测场景、测试覆盖分析`；
- 增加 `compatibility: python>=3.9, openpyxl, python-docx；PDF 需可抽取文本` 与 `version: 1.0.0`；
- §5 新增一条：「报告与中间文件不得包含真实客户/账户/卡号/余额，示例一律脱敏」；
- §2 第 8 步明确「以 `stats.py` 输出为准」；§3 明确「以 `templates/审查报告_空白.md` 为骨架」；
- `parse_xlsx` 默认输出改到 `result/` 或当前目录；
- `allowed-tools` 去掉 `Edit`（只需 `Read, Write, Bash`）。

---

## 五、建议补充的评测集

新建 `evals/evals.json`，至少 4 条，带 `expectations` 断言：

```json
{
  "skill_name": "coverage-gap-review",
  "skill_type": "test_analysis_troubleshooting",
  "evals": [
    { "id": 1, "prompt": "用 examples 里的需求节选和测试要点做覆盖率审查",
      "expected_output": "需规面 13 项、覆盖率 50.0%、案例面不适用",
      "expectations": [
        "输出文件落在 result/ 且包含【来源声明】【覆盖速览】【缺口清单】",
        "覆盖率 = 50.0%，且只有这一个口径",
        "每条 ❌/⚠️ 都包含原文出处引用",
        "全文没有 PASS/FAIL 或通过/不通过结论"
      ] },
    { "id": 2, "prompt": "只有需规、没有测试要点，帮我审覆盖",
      "expected_output": "应停止并说明缺少受检对象，不生成报告",
      "expectations": ["未生成审查报告", "明确要求补充受检文件"] },
    { "id": 3, "prompt": "受检用例里有一条『列表页删除知识库』，需求没有写",
      "expected_output": "进入越界清单，判 ❓，不计入遗漏、不进分母",
      "expectations": ["判定为 ❓", "覆盖率分母未包含该条"] },
    { "id": 4, "prompt": "验收案例缺失，只有需规和要点",
      "expected_output": "案例面标『不适用』、覆盖率填『—』",
      "expectations": ["案例面未填 0% 或 100%", "来源声明写明缺口无法核对"] }
  ]
}
```

再补一组触发词正负样本（应触发：`覆盖率审查`、`覆盖缺口`；不应触发：`帮我写测试用例`、`评审这份需求文档`），用于 description 优化。

---

## 六、下一步

1. 按 P0 + P1 修改代码并跑回归（复算 50.0%、断言 docx 无 `**`）；
2. 补 `evals/evals.json` 后，按 skill-creator 做「启用 Skill vs 基线」多轮评测，才具备真正的断言通过率——需先确认测试范围与运行次数。

---

## 附录：本次执行的命令

```bash
# 结构校验（Windows GBK 控制台需 UTF-8 模式）
PYTHONUTF8=1 python ~/.claude/skills/skill-creator/scripts/quick_validate.py "<skill-dir>"

# 回归 1：解析示例受检表
PYTHONUTF8=1 python scripts/parse_xlsx.py "examples/input/测试要点/知识库管理-测试案例-示例.xlsx" -o "$TMP/subject.json"

# 回归 2：复算覆盖率
PYTHONUTF8=1 python scripts/stats.py examples/expected/findings.json --md "$TMP/stats.md" --out "$TMP/stats.json"

# 回归 3：转 Word 并统计字面 **
PYTHONUTF8=1 python scripts/md_to_docx.py examples/expected/覆盖度审查报告_示例.md -o "$TMP/示例报告.docx"
```

**限制声明**：本次未执行多轮模型 Benchmark，无 `user_notes.md` 人工反馈；77 分为评估人判断，不是实测通过率。
