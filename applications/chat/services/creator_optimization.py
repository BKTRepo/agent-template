"""Optimization produces a proposal. Only explicit user confirmation saves a skill."""
import difflib
import hashlib
import json
from types import SimpleNamespace
from fastapi import HTTPException
from tortoise.transactions import in_transaction
from applications.chat.models.creator_model import SkillOptimizationRecord
from applications.chat.schemas.creator_schema import OptimizationOutput
from applications.wrq.agent.services.developer_skill_crud import DeveloperSkillCrud
from .creator_report_files import load_report, write_report
from .creator_reports import optimization_markdown
from .creator_storage import put_file, read_file, json_bytes


async def owned_optimization(record_id, user):
    row = await SkillOptimizationRecord.get_or_none(id=record_id, owner_user_id=user.id)
    if not row:
        raise HTTPException(404, '优化记录不存在或无权访问')
    return row


async def optimization_summary(row):
    data = load_report(row.report_key, row.report_hash) if row.report_key else {}
    return {'id': row.id, 'status': row.status, 'skill_id': row.skill_id, 'base_revision': row.base_revision,
            'applied_revision': row.applied_revision, 'change_summary': data.get('summary', row.change_summary or ''),
            'has_report': bool(row.report_key), 'has_changes': bool(data.get('file_diffs')) if row.report_key else row.status == 'applied', 'created_at': row.created_at}


async def register_optimization(task, package, user, context, value, input_dir, db):
    from .creator_service import inspect_package
    result = OptimizationOutput.model_validate(value).model_dump()
    record = await SkillOptimizationRecord.filter(id=context['optimization_id'], owner_user_id=user.id).using_db(db).select_for_update().first()
    if not record or record.status not in ['pending', 'running']:
        raise HTTPException(409, '优化任务已结束或已生成结果')
    metadata, _, files = inspect_package(read_file(package.storage_key, package.sha256))
    target = context['target']
    if metadata['technical_name'] != target['technical_name']:
        raise HTTPException(422, '优化包修改了原技能技术名称，未生成可保存结果')
    if not {item['path'] for item in target['resources']}.issubset(files):
        raise HTTPException(422, '优化包缺少原有资源，未生成可保存结果')
    before = {}
    for name, digest in context['target_manifest'].items():
        contents = (input_dir / 'target_skill' / name).read_bytes()
        if hashlib.sha256(contents).hexdigest() != digest:
            raise HTTPException(409, '原始快照校验失败，请重新优化')
        before[name] = contents
        put_file(f'optimizations/{record.id}/before/{name}', contents)
    diffs, remaining = [], 500000
    for name in sorted(set(before) | set(files)):
        old, new = before.get(name), files.get(name)
        if old == new: continue
        item = {'path': name, 'change': 'added' if old is None else 'removed' if new is None else 'modified',
                'before_sha256': hashlib.sha256(old).hexdigest() if old is not None else None,
                'after_sha256': hashlib.sha256(new).hexdigest() if new is not None else None}
        try:
            old_text, new_text = (old or b'').decode('utf-8'), (new or b'').decode('utf-8')
            if '\x00' in old_text + new_text: raise UnicodeError()
            # Bound diff work as well as output; full files remain in the immutable archives.
            limit = min(20000, max(0, remaining))
            if max(len(old_text), len(new_text)) > 200000 or not limit:
                item.update(binary=False, diff='文件较大，请下载包内文件查看完整内容。', truncated=True)
            else:
                difference = ''.join(difflib.unified_diff(old_text.splitlines(keepends=True), new_text.splitlines(keepends=True), fromfile='修改前/' + name, tofile='修改后/' + name))
                item.update(binary=False, diff=difference[:limit], truncated=len(difference) > limit)
                remaining -= len(item['diff'])
        except UnicodeError:
            item.update(binary=True, diff='二进制文件内容已变化。', truncated=False)
        diffs.append(item)
    reference = context.get('source_report_ref')
    source = load_report(reference['key'], reference['sha256']) if reference else {}
    chosen = set(context.get('direction_ids', []))
    result.update(target={key: target[key] for key in ['name', 'skill_id', 'skill_version_id', 'revision', 'version']},
        selected_directions=[item for item in source.get('suggestions', []) if item['id'] in chosen], additional_request=context.get('additional_request', ''),
        source_report_id=record.report_id, file_diffs=diffs, metrics=context.get('metrics', {}),
        execution_trace=context.get('execution_trace', []), regression_results=value.get('regression_results', []))
    commands = {item['id'] for item in result['execution_trace'] if item.get('command')}
    verified_run = any(item.get('id') in commands and 'result' in item for item in result['execution_trace'])
    if result['regression_results'] and not verified_run:
        result['regression_results'] = [{**item, 'result': '未验证（无SDK执行记录）：' + item.get('result', '')} for item in result['regression_results']]
        result['limitations'].append('回归结果缺少SDK执行记录支持，不能视为实际通过。')
    key = f'optimizations/{record.id}/report.md'
    definitions = {key: result[key] for key in ['target', 'selected_directions', 'additional_request', 'source_report_id']}
    digest, _ = write_report(key, optimization_markdown(record, result), definitions)
    context_key = f'optimizations/{record.id}/context.json'
    context_hash = put_file(context_key, json_bytes(context))
    record.package_id, record.task_id, record.status = package.id, task.id, 'ready'
    record.report_key, record.report_hash = key, digest
    record.context_key, record.context_hash = context_key, context_hash
    record.change_summary = ''  # report content remains in files, not in SQL
    await record.save(using_db=db)


async def apply_saved_optimization(record_id, user):
    from .creator_service import apply_optimization, owned_package
    row = await owned_optimization(record_id, user)
    async with in_transaction() as db:
        await DeveloperSkillCrud.lock_name_catalog(db)
        row = await SkillOptimizationRecord.filter(id=row.id).using_db(db).select_for_update().first()
        if row.status == 'applied':
            return {'skill_id': row.skill_id, 'revision': row.applied_revision, 'skill_version_id': row.applied_version_id}
        if row.status != 'ready' or not row.package_id or not row.context_key:
            raise HTTPException(409, '优化结果尚未生成或不可保存')
        if not load_report(row.report_key, row.report_hash).get('file_diffs'):
            raise HTTPException(409, '优化结果没有实际文件改动，无需保存；技能状态保持不变')
        context = json.loads(read_file(row.context_key, row.context_hash))
        if context['target']['skill_id'] != row.skill_id or context['target']['revision'] != row.base_revision:
            raise HTTPException(409, '优化结果与原技能快照不一致')
        package = await owned_package(row.package_id, user)
        await apply_optimization(SimpleNamespace(id=row.task_id), package, user, context, db)
        await row.refresh_from_db(using_db=db)
        return {'skill_id': row.skill_id, 'revision': row.applied_revision, 'skill_version_id': row.applied_version_id}
