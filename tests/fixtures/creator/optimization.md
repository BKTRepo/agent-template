# 「03-覆盖率审查」优化记录

- **优化日期**：2026-12-01
- **基线版本**：1.0.0（备份：`03-覆盖率审查-workspace/backup-v1.0.0_2026-12-01/`）
- **目标版本**：1.1.0
- **依据**：`2026-12-01_Skill评测报告.md`

## 一、改动清单

### P0

| 问题 | 改动文件 | 具体改动 |
|---|---|---|
| `stats.py` 在 Windows GBK 控制台崩溃 | `scripts/stats.py` | 控制台改为纯中文/数字输出，统一 UTF-8；emoji 仅写入 md 文件 |
| Word 导出残留 90 处字面 `**` | `scripts/md_to_docx.py` | 新增行内 `**加粗**` / `` `代码` `` 解析；新增代码块渲染 |

### P1

| 问题 | 改动文件 | 具体改动 |
|---|---|---|
| 关键列未解析，输入体检无法落地 | `scripts/parse_xlsx.py` | 增加 `步骤/预期值/正反/前置条件/需求来源`；输出 `_health` 空值率并 WARN |
| 验收案例无解析路径 | `scripts/parse_cases.py`（新增） | 按联调案例编号聚合，支持合并单元格续行，输出 `_health` |
| `❓` 分母口径漏洞 | `scripts/stats.py`、`SKILL.md`、模板、参考 | `unknown` 必须带 `scope`：`extra` 不进分母；`baseline` 计分母按 0 分 |
| 空 items 输出 0.0% | `scripts/stats.py` | 分母为 0 输出"不适用"，退出码 2 提示检查输入 |
| "测试点"列双映射 | `scripts/parse_xlsx.py` | 从 `intent` 同义词中移除，仅保留在 `title` |
| 编号列部分为空被拆条 | `parse_xlsx.py` / `parse_cases.py` | 编号列有值时空白行按合并续行并组；整列空才退回序号/行号 |

### P2

| 问题 | 改动文件 | 具体改动 |
|---|---|---|
| 回归编号不一致 | `examples/expected/覆盖度审查报告_示例.md`、`findings.json` | 统一为 1~7；越界项标注 `scope=extra` |
| 触发词缺"覆盖率审查" | `SKILL.md` frontmatter | 补充覆盖率审查/评审、覆盖缺口、漏测场景、测试覆盖分析 |
| 缺 `compatibility`/版本 | `SKILL.md` | 增加 `compatibility` 与 `metadata.version: 1.1.0` |
| 数据保护条款不在正文 | `SKILL.md` §5、模板、示例报告 | 增加"报告/中间 json/示例不得含真实客户数据" |
| 未明确统计脚本为唯一口径 | `SKILL.md` §2 第8步、§3 | 明确以 `stats.py` 输出为准，速览表不得手改 |
| 未指定模板骨架 | `SKILL.md` §3 | 明确以 `templates/审查报告_空白.md` 为骨架 |
| `allowed-tools` 过宽 | `SKILL.md` frontmatter | 去掉 `Edit` |
| 缺 evals | `evals/evals.json`（新增） | 4 条任务级评测用例与断言 |
| 缺一键回归 | `scripts/selfcheck.py`（新增） | 检查 7 条 / 50.0% / docx 无 `**` |

## 二、回归结果

| 检查 | 基线（1.0.0） | 目标（1.1.0） |
|---|---|---|
| `parse_xlsx.py` 示例表 | 7 条，编号 1~7 | 7 条，编号 1~7，`_health` 正常 |
| `stats.py` 无 UTF-8 环境 | **崩溃，无输出文件** | 正常输出，退出码 0 |
| `stats.py` 示例 findings | 50.0% | 50.0%（口径未变） |
| `stats.py` 空 items | 0.0% | 不适用，退出码 2 |
| `stats.py` 缺 scope 的 unknown | 不校验 | 明确报错 |
| `md_to_docx.py` 示例报告 | 90 处 `**` | 0 处 `**`，加粗标签保留为 run |
| `parse_cases.py` 合并单元格 | 无此能力 | 续行正确并组，WARN 提示 |
| `quick_validate.py` | `Skill is valid!` | `Skill is valid!` |
| `selfcheck.py` | 无 | PASS |

## 三、未做与残余风险

1. **未执行多轮模型 Benchmark**：`evals/evals.json` 已建立，但尚未跑「启用 Skill vs 基线」多轮评测，因此没有断言通过率。下一步建议按 skill-creator 流程执行。
2. **需规 PDF/docx 抽取仍依赖外部工具**：已在 SKILL 中写明 `pdftotext -layout` / `python-docx` 兜底与"抽不出就停"的要求，但未内置 OCR。
3. **部分空编号按合并单元格处理是假设**：脚本会 WARN；若实际每行是独立用例，需回填编号后重跑。这一假设已在 SKILL §2 第 0 步写明。
4. **代码块中的 `**` 会按原样保留**：这是有意行为（代码块不解析 Markdown）；`selfcheck` 只检查示例报告正文。
5. **目录名与 Skill 标识不一致**：目录仍为 `03-覆盖率审查`，frontmatter `name` 为 `coverage-gap-review`。这是发行包编号与稳定标识的取舍，未重命名以免破坏现有引用。

## 四、建议的下一步

1. 用真实脱敏项目跑 2~3 条 `evals.json` 用例，补 `expectations` 的实际通过/失败证据；
2. 增加一条未参与调优的保留案例，验证 `parse_cases.py` 对真实验收案例表的列名适配；
3. 若团队需要 Word 交付，重点抽查三线表列宽与长文本换行（当前未设列宽）。
