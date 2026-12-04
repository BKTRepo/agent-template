"""Canonical Markdown reports and rebuildable, file-based presentation indexes."""
import hashlib
import json
import re
from markdown_it import MarkdownIt
from .creator_storage import put_file, read_file, json_bytes

PARSER_VERSION = '1'


def clean_heading(text):
    return re.sub(r'^[一二三四五六七八九十\d]+[、.．]\s*', '', text).strip()


def parse_markdown(raw, metadata=None):
    text = raw.decode('utf-8-sig') if isinstance(raw, bytes) else raw
    lines = text.splitlines()
    tokens = MarkdownIt('commonmark').enable('table').parse(text)
    headings = []
    for index, token in enumerate(tokens):
        if token.type == 'heading_open':
            headings.append({'level': int(token.tag[1:]), 'title': tokens[index + 1].content,
                             'start': token.map[0], 'body': token.map[1]})
    for index, heading in enumerate(headings):
        heading['end'] = next((item['start'] for item in headings[index + 1:] if item['level'] <= heading['level']), len(lines))

    def section(name):
        return next((h for h in headings if h['level'] == 2 and clean_heading(h['title']).startswith(name)), None)

    def body(h):
        return '\n'.join(lines[h['body']:h['end']]).strip() if h else ''

    def tables(start, end):
        rows, row = [], None
        for index, token in enumerate(tokens):
            if token.type == 'tr_open' and token.map and start <= token.map[0] < end:
                row = []
            elif token.type in ('th_open', 'td_open') and row is not None:
                row.append(tokens[index + 1].content)
            elif token.type == 'tr_close' and row is not None:
                rows.append(row); row = None
        return rows

    def entries(name, prefix):
        h = section(name)
        if not h: return []
        children = [item for item in headings if h['body'] <= item['start'] < h['end'] and item['level'] > 2]
        result = []
        for child in children:
            priority = re.search(r'\b(P[0-3])\b', child['title'], re.I)
            rank = priority[1].upper() if priority else 'UNRATED'
            nested = [item for item in children if child['body'] <= item['start'] < child['end'] and item['level'] > child['level']]
            if nested: continue  # priority group, not an additional duplicate finding
            rows = tables(child['body'], child['end'])
            if len(rows) > 1:
                header = rows[0]
                for values in rows[1:]:
                    columns = dict(zip(header, values))
                    title = columns.get('问题') or columns.get('标题') or values[0]
                    identity = columns.get('#') or str(len(result) + 1)
                    result.append({'id': f'{prefix}-{rank}-{identity}', 'priority': rank, 'title': title,
                        'detail': '\n'.join(f'**{key}**：{value}' for key, value in columns.items() if key not in ['#', '问题', '标题']), 'issue_ids': []})
            else:
                match = re.match(r'(P[0-3][-－]\d+)\s*[:：]?\s*(.*)', child['title'], re.S | re.I)
                custom = re.match(r'(?:P[0-3]|未分级)\s*·\s*(\S+)\s+(.*)', child['title'], re.S | re.I)
                identity = match[1].upper().replace('－', '-') if match else f'{prefix}-{rank}-{len(result) + 1}'
                detail = body(child)
                links = re.match(r'^\*\*对应问题\*\*[：:]([^\n]+)', detail)
                result.append({'id': custom[1] if custom else identity, 'priority': rank,
                    'title': match[2] if match else custom[2] if custom else child['title'],
                    'detail': detail, 'issue_ids': links[1].split('、') if links else []})
        if not children and body(h):
            result.append({'id': f'{prefix}-1', 'priority': 'UNRATED', 'title': name, 'detail': body(h), 'issue_ids': []})
        return result

    data = dict(metadata or {})
    if not data.get('target'):
        title = next((h['title'] for h in headings if h['level'] == 1), 'Skill')
        data['target'] = {'name': title.split(' · ')[0]}
    score = re.search(r'^- (?:\*\*)?评分(?:\*\*)?[：:]\s*([\d.]+)', text, re.M)
    verdict = re.search(r'^- (?:\*\*)?结论(?:\*\*)?[：:]\s*(.+)', text, re.M)
    if score: data['score'] = float(score[1])
    else: data.setdefault('score', None)
    if verdict: data['verdict'] = verdict[1]
    data.setdefault('verdict', 'NOT_VERIFIABLE')
    data['dimensions'] = []
    score_section = section('评分与证据')
    if score_section:
        definitions = data.get('dimension_definitions', [])
        for child in [h for h in headings if score_section['body'] <= h['start'] < score_section['end'] and h['level'] == 3]:
            label, _, value = child['title'].rpartition(' · ')
            definition = next((d for d in definitions if d['label'] == label), {})
            data['dimensions'].append({'key': definition.get('key', label), 'label': label,
                'score': float(value) if re.fullmatch(r'\d+(?:\.\d+)?', value) else None,
                'verdict': definition.get('verdict', 'not_verifiable'), 'evidence': [body(child)]})
    else:
        for index, token in enumerate(tokens):
            if token.type == 'table_open' and token.map:
                rows = tables(*token.map)
                if rows and rows[0] and '维度' in rows[0][0]:
                    for values in rows[1:]:
                        if '合计' in values[0]:
                            match = re.search(r'(\d+(?:\.\d+)?)\s*/\s*100', values[1])
                            if match: data['score'] = float(match[1])
                            continue
                        match = re.search(r'(\d+(?:\.\d+)?)', values[1])
                        maximum = re.search(r'\((\d+)\)', values[0])
                        data['dimensions'].append({'key': f'dimension-{len(data["dimensions"])}', 'label': values[0],
                            'score': float(match[1]) if match else None, 'max_score': int(maximum[1]) if maximum else 100,
                            'verdict': 'not_verifiable', 'evidence': values[2:]})
    data.update(summary=body(section('总体结论')), issues=entries('问题清单', 'issue'),
                suggestions=entries('修改建议', 'suggestion'), changes=entries('改动清单', 'change'))
    if section('优化范围'):
        data['selected_directions'] = entries('优化范围', 'direction')
    if section('其他诉求'):
        data['additional_request'] = body(section('其他诉求'))
    issue_ids = {row['id'] for row in data['issues']}
    for row in data['suggestions']:
        if not row['issue_ids'] and row['id'] in issue_ids: row['issue_ids'] = [row['id']]
    if not data['summary']:
        data['summary'] = body(section('优化结论'))
    for title, key in [('未验证事项和限制', 'limitations'), ('未做与残余风险', 'limitations'),
                       ('严重问题', 'critical_failures'), ('执行证据文件', 'evidence_files')]:
        h = section(title)
        if h: data[key] = [body(h)] if body(h) else []
    for title, key in [('测试案例', 'test_cases'), ('实际执行记录', 'execution_trace'), ('运行指标', 'metrics'), ('文件差异', 'file_diffs')]:
        h = section(title)
        if h:
            fence = next((token for token in tokens if token.type == 'fence' and h['body'] <= token.map[0] < h['end'] and token.info.strip() == 'json'), None)
            if fence:
                try: data[key] = json.loads(fence.content)
                except ValueError: pass
    h = section('回归结果')
    if h:
        rows = tables(h['body'], h['end'])
        data['regression_results'] = [dict(zip(rows[0], row)) for row in rows[1:]] if rows else []
    return data


def write_report(key, markdown, metadata):
    digest = put_file(key, markdown)
    put_file(key + '.meta.json', json_bytes(metadata))
    data = parse_markdown(markdown, metadata)
    put_file(key + '.view.json', json_bytes({'parser_version': PARSER_VERSION, 'markdown_sha256': digest, 'data': data}))
    return digest, data


def load_report(key, digest):
    raw = read_file(key, digest)
    if key.endswith('.json'):  # previous local implementation; keep historical files readable
        from .creator_reports import present_evaluation
        return present_evaluation(json.loads(raw))
    actual = hashlib.sha256(raw).hexdigest()
    try:
        cached = json.loads(read_file(key + '.view.json'))
        if cached['parser_version'] == PARSER_VERSION and cached['markdown_sha256'] == actual:
            return cached['data']
    except Exception as exc:
        # A missing/corrupt derived index never destroys the original downloadable report.
        from fastapi import HTTPException
        if not isinstance(exc, (ValueError, KeyError, OSError, HTTPException)): raise
    try: metadata = json.loads(read_file(key + '.meta.json'))
    except Exception:
        metadata = {}
    data = parse_markdown(raw, metadata)
    put_file(key + '.view.json', json_bytes({'parser_version': PARSER_VERSION, 'markdown_sha256': actual, 'data': data}))
    return data
