"""Report presentation preserves source priorities; historical unranked text stays unranked."""
import json
import re


def findings(rows, prefix):
    result = []
    for index, row in enumerate(rows or []):
        if isinstance(row, dict):
            item = {**row, 'id': row.get('id') or f'{prefix}-{index + 1}',
                    'priority': row.get('priority') or 'UNRATED', 'title': row.get('title') or '',
                    'detail': row.get('detail') or '', 'issue_ids': row.get('issue_ids') or []}
        else:
            text = str(row)
            match = re.match(r'^\s*(?:#{1,6}\s*)?(P[0-3])(?:[-－](\d+))?\s*[:：—–-]?\s*(.*)', text, re.S | re.I)
            item = {'id': f'{prefix}-{index + 1}', 'priority': 'UNRATED', 'title': text, 'detail': '', 'issue_ids': []}
            if match:
                item.update(priority=match[1].upper(), title=match[3] or text)
                if match[2]: item['id'] = f'{match[1].upper()}-{match[2]}'
        result.append(item)
    return result


def present_evaluation(data):
    return {**data, 'issues': findings(data.get('issues'), 'issue'),
            'suggestions': findings(data.get('suggestions'), 'suggestion')}


def finding_text(item):
    if not isinstance(item, dict): return str(item)
    priority = item.get('priority', 'UNRATED')
    label = priority if priority != 'UNRATED' else '未分级'
    identity = item.get('id', '')
    heading = identity if identity.startswith(label) else f'{label} · {identity}'
    detail = item.get('detail', '')
    if item.get('issue_ids') and not detail.startswith('**对应问题**'):
        detail = '**对应问题**：' + '、'.join(item['issue_ids']) + ('\n\n' + detail if detail else '')
    return heading + ' ' + item.get('title', '') + ('\n\n' + detail if detail else '')


def evaluation_markdown(row, data):
    data = present_evaluation(data)
    lines = [f'# {data["target"]["name"]} · Skill 评测报告', '',
        f'- 技能修订：{row.skill_revision}', f'- 评测时间：{row.created_at}',
        f'- 评分：{data.get("score") if data.get("score") is not None else "未验证"}', f'- 结论：{data.get("verdict", "未验证")}',
        '', '## 总体结论', '', data['summary'], '', '## 评分与证据', '']
    weights = data.get('scorecard', {}).get('default_weights', {})
    if weights:
        lines.extend(['各维度使用 0–100 分，总分按以下权重计算；不适用项剔除后归一化：', '',
            '、'.join(f'{item["label"]} {weights.get(item["key"], 0)}%' for item in data['dimensions']), ''])
    for item in data['dimensions']:
        lines.extend([f'### {item["label"]} · {item["score"] if item["score"] is not None else "未验证／不适用"}',
            '', '\n'.join('- ' + str(value) for value in item['evidence']), ''])
    for title, values in [('问题清单', data['issues']), ('修改建议', data['suggestions'])]:
        lines.extend(['## ' + title, ''])
        for item in values: lines.extend(['### ' + finding_text(item), ''])
    for title, key in [('未验证事项和限制', 'limitations'), ('严重问题', 'critical_failures'), ('执行证据文件', 'evidence_files')]:
        lines.extend(['## ' + title, '', '\n'.join('- ' + str(value) for value in data.get(key, [])), ''])
    for title, key in [('测试案例', 'test_cases'), ('实际执行记录', 'execution_trace'), ('运行指标', 'metrics')]:
        lines.extend(['## ' + title, '', '```json', json.dumps(data.get(key), ensure_ascii=False, indent=2), '```', ''])
    return '\n'.join(lines).encode('utf-8')


def optimization_markdown(row, data):
    lines = [f'# {data["target"]["name"]} · 优化记录', '', f'- 优化时间：{row.created_at}',
        f'- 基线版本：{data["target"].get("version") or "尚未发布"}', f'- 基线修订：{row.base_revision}',
        f'- 来源评测报告：{row.report_id}', '', '## 优化结论', '', data['summary'], '', '## 优化范围', '']
    for item in data.get('selected_directions', []):
        lines.extend(['### ' + finding_text(item), ''])
    lines.extend(['## 其他诉求', '', data.get('additional_request', '') or '无', '', '## 改动清单', ''])
    for item in data['changes']:
        lines.extend(['### ' + finding_text(item), ''])
    lines.extend(['## 回归结果', '', '| 检查 | 结果 |', '|---|---|'])
    for item in data.get('regression_results', []):
        lines.append('| ' + str(item.get('check', '')).replace('|', '\\|').replace('\n', '<br>') + ' | ' + str(item.get('result', '')).replace('|', '\\|').replace('\n', '<br>') + ' |')
    lines.extend(['', '## 未做与残余风险', '', '\n\n'.join(data.get('limitations', [])), ''])
    for title, key in [('文件差异', 'file_diffs'), ('实际执行记录', 'execution_trace'), ('运行指标', 'metrics')]:
        lines.extend(['## ' + title, '', '```json', json.dumps(data.get(key, []), ensure_ascii=False, indent=2), '```', ''])
    return '\n'.join(lines).encode('utf-8')
