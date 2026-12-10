# 银行测试团队版 Skill Creator

本安装包基于 Anthropic 上游 `skill-creator` 改造，面向银行金融科技部测试团队。主 Skill 指令、评测 Agent 和银行测试参考说明已本地化为简体中文；程序代码、目录名、命令行参数、JSON 字段名及枚举值保留英文，以确保兼容性。

## 保留的上游能力

保留 Skill 编写、评测迭代、评分 Agent、盲测比较、事后分析、基准汇总、评审页面、触发描述优化、结构校验和打包脚本。原有 JSON 字段名和查看器数据结构保持兼容。

## 新增的银行测试能力

- 银行测试 Skill 类型分类及分类评测指引。
- 通用执行质量、测试专业质量、银行业务质量三层评测。
- 可配置加权评分、关键失败覆盖机制和来源追溯要求。
- 敏感数据、凭据、SQL 写操作、生产变更、权限和审计边界检查。
- CSV/XLSX/JSON 测试集标准化脚本。
- 合成测试案例和银行测试评测模板。

## 安装与使用

1. 将本目录解压到 Claude Code 的 Skills 目录，例如 `~/.claude/skills/skill-creator/`。
2. 确认 `SKILL.md` 位于该目录根目录。
3. 重启或重新加载 Claude Code，然后用中文提出创建、评测或优化 Skill 的任务。
4. 导入团队测试集：

   ```bash
   python scripts/normalize_bank_evals.py team_cases.xlsx --skill-name api-test-skill --default-skill-type api_automation -o evals/evals.json
   ```

5. 检查转换后的案例，并将占位来源替换为已批准的行内需求、规范或接口文档引用，再开始正式评测。

XLSX 支持需要安装 `openpyxl`；JSON 和 CSV 仅依赖 Python 标准库。

## 重要限制

- 本包不包含银行内部需求、交易规则、错误码字典、数据库结构、测试规范或安全制度，不会自行编造这些内容。
- 默认权重和阈值仅为建议起点，不是监管规定或行业统一标准。应使用团队真实测试集和评审人员进行校准。
- 上游基准输出仍保持兼容。银行专属加权分和发布状态属于扩展报告层；若执行 Agent 未按扩展评分指令执行，原始汇总脚本不会自动生成这些字段。
- 活跃用户、采纳率、复用率、人工替代率和调用量必须来自平台埋点，不能从 Skill 基准评测推算。

## 目录说明

- `SKILL.md`：主流程与执行指令
- `agents/`：评分、盲测比较、事后分析 Agent
- `references/banking_test_evaluation.md`：分类、评分维度、安全检查和方法
- `references/banking_scorecard.json`：可配置评分卡
- `references/banking_eval_template.json`：评测案例模板
- `scripts/normalize_bank_evals.py`：JSON/CSV/XLSX 转换工具
- `evals/evals.json`：示例评测集
