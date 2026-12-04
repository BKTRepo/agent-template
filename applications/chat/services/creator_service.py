"""Creator workflows reuse skill versions/import/save contracts, never write fake skills."""
import asyncio
import hashlib
import html
import io
import json
from datetime import datetime
from pathlib import Path
import shutil
import stat
import tempfile
import uuid
import zipfile
from fastapi import HTTPException, UploadFile
from tortoise.transactions import in_transaction
from applications.chat.models.chat_model import ChatConversation, ChatTask
from applications.chat.models.creator_model import SkillCreatorPackage, SkillEvaluationReport, SkillOptimizationRecord
from applications.chat.schemas.creator_schema import EvaluationOutput
from applications.wrq.agent.models.agent_model import (Skill, SkillVersion, SkillForm, SkillResourceBinding,
    Source, ResourceCategory, DeveloperSkillClass, TestStage)
from applications.wrq.agent.services.developer_skill_crud import DeveloperSkillCrud, DeveloperError
from applications.wrq.agent.services.skill_definition import parse_definition
from applications.wrq.agent.services.skill_package_builder import safe_relative_path, NAME_RE
from applications.wrq.markdown_storage import read_markdown
from applications.wrq.auth import user_login_name
from .creator_report_files import load_report, write_report
from .creator_reports import present_evaluation, evaluation_markdown, finding_text
from .creator_storage import BUILTIN_ROOT, builtin_info, creator_root, stored_path, put_file, read_file, json_bytes


def evaluation_prompt(name):
    return f'请评测技能「{name}」：按大类契约逐项检查结构合规、输出质量、边界覆盖与成本，给出评分和可采纳的修改建议。'


def optimization_prompt(name):
    return f'请优化技能「{name}」：根据评测报告中的修改建议优化实现。要求不改变入参、出参与错误码，只优化实现，并给出变更说明。'


async def initialize_history(conversation):
    from .history_files import sync_history
    conversation.history_path = f'{conversation.user_id}/{conversation.id}.jsonl'
    await conversation.save(update_fields=['history_path'])
    try:
        await sync_history(conversation.user_id, conversation.id, create=True)
    except Exception:
        await conversation.delete()
        raise HTTPException(503, '创建会话文件失败，请检查存储目录') from None


async def open_creator(body, user):
    from configure import PROJECT_CONFIG
    if not PROJECT_CONFIG.SKILL_CREATOR_ENABLED:
        raise HTTPException(503, 'Skill Creator 暂不可用')
    if body.mode != 'create':
        raise HTTPException(409, '本期仅支持使用 Skill Creator 新建技能')
    allowed = {'name', 'class_id', 'application_paso', 'test_stage_id'}
    context = {'mode': 'create', 'suggested_context': {key: value for key, value in body.suggested_context.items()
        if key in allowed and isinstance(value, (str, int))}}
    prompt = '用skill-creator帮我生成一个Skill：它的作用是把（填写输入）变成（填写产物），面向（填写应用/测试阶段）'
    conversation = await ChatConversation.create(user_id=user.id, title='Skill Creator · 新建技能',
        system_skills=['skill-creator'], workflow_context=context)
    await initialize_history(conversation)
    from .chat_service import conversation_data
    return {'conversation': await conversation_data(conversation), 'prompt': prompt, 'builtin': builtin_info()['name']}


async def freeze_context(conversation, user, db=None):
    if 'skill-creator' not in (conversation.system_skills or []):
        return None
    info = builtin_info()
    from configure import PROJECT_CONFIG
    if not PROJECT_CONFIG.SKILL_CREATOR_ENABLED:
        raise HTTPException(503, 'Skill Creator 暂不可用')
    flow = conversation.workflow_context or {}
    if flow.get('mode', 'create') != 'create':
        raise HTTPException(409, '本期暂不开放技能评测和优化，请新建创作会话')
    result = {'mode': 'create', 'creator_version': info['version'],
              'suggested_context': dict(flow.get('suggested_context', {}))}
    hint = result['suggested_context'].get('class_id')
    if str(hint).isdigit() and 0 < int(hint) <= 2147483647:
        from applications.wrq.agent.services.skill_class_service import available_classes, published_content
        klass = await available_classes().filter(id=int(hint)).first()
        if klass:
            result['suggested_class_snapshot'] = published_content(klass)
            snapshot = result['suggested_class_snapshot']
            stage = await TestStage.get_or_none(id=snapshot.get('test_stage_id')) if snapshot.get('test_stage_id') else None
            result['suggested_context'].update(class_name=snapshot.get('name'),
                test_stage_id=snapshot.get('test_stage_id'), test_stage_name=stage.name if stage else None)
    return result


def stage_creator(context, input_dir):
    if not context:
        return
    if context.get('mode') != 'create':
        raise RuntimeError('本期暂不开放技能评测和优化')
    if builtin_info()['version'] != context['creator_version']:
        raise RuntimeError('Skill Creator 已更新，请重新发起任务')
    shutil.copytree(BUILTIN_ROOT, input_dir / 'system_skills/skill-creator')
    (input_dir / 'creator_context.json').write_bytes(json_bytes(context))


def inspect_package(data):
    if len(data) > 50 * 1024 * 1024:
        raise ValueError('生成技能包超过50MB')
    manifest, contents, keys, size = [], {}, set(), 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if len(archive.infolist()) > 1000:
            raise ValueError('技能包文件过多')
        for info in archive.infolist():
            name = safe_relative_path(info.filename.rstrip('/'))
            if info.is_dir():
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG)) or info.flag_bits & 1:
                raise ValueError('技能包包含不支持的文件')
            key = name.casefold()
            if key in keys:
                raise ValueError('技能包路径重复')
            keys.add(key)
            size += info.file_size
            if size > 50 * 1024 * 1024 or info.file_size > 20 * 1024 * 1024:
                raise ValueError('解压后文件超过限制')
            contents[name] = archive.read(info)
        definitions = [name for name in contents if name.split('/')[-1] == 'SKILL.md']
        if len(definitions) != 1:
            raise ValueError('生成包必须且只能包含一个SKILL.md')
        definition = definitions[0]
        prefix = definition[:-len('SKILL.md')]
        if any(not name.startswith(prefix) for name in contents):
            raise ValueError('技能包存在技能目录之外的文件')
        normalized = {name[len(prefix):]: value for name, value in contents.items()}
        raw = normalized['SKILL.md'].decode('utf-8-sig')
        header, body = parse_definition(raw)
        if not NAME_RE.fullmatch(str(header.get('name', ''))):
            raise ValueError('生成技能的技术名称格式无效')
        for name, value in normalized.items():
            manifest.append({'path': name, 'size': len(value), 'sha256': hashlib.sha256(value).hexdigest()})
        from applications.wrq.agent.services.skill_package_builder import SkillPackageBuilder
        with tempfile.TemporaryDirectory(prefix='creator-package-check-') as temporary:
            directory = Path(temporary)
            for name, value in normalized.items():
                target = directory / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(value)
            SkillPackageBuilder(directory)._validate_directory(directory, header['name'])
    return {'name': header.get('metadata', {}).get('display_name', header['name']) if isinstance(header.get('metadata'), dict) else header['name'],
            'technical_name': header['name'], 'description': header['description'], 'instructions': body,
            'compatibility': header.get('compatibility', '')}, manifest, normalized


async def owned_package(package_id, user):
    row = await SkillCreatorPackage.get_or_none(id=package_id, owner_user_id=user.id)
    if not row:
        raise HTTPException(404, '技能包不存在或无权访问')
    return row


def check_contract(files, contract):
    from applications.wrq.agent.services.skill_contract_validation import validate_declared_schemas
    try:
        return validate_declared_schemas(files, contract)
    except DeveloperError as exc:
        raise HTTPException(422, str(exc)) from None


async def owned_report(report_id, user):
    row = await SkillEvaluationReport.get_or_none(id=report_id, owner_user_id=user.id)
    if not row:
        raise HTTPException(404, '评测报告不存在或无权访问')
    return row


async def register_package(task, data, user_id, context, db=None):
    if context.get('mode') != 'create':
        raise HTTPException(409, '本期仅支持生成新技能包')
    metadata, manifest, files = await asyncio.to_thread(inspect_package, data)
    validation = check_contract(files, context.get('suggested_class_snapshot') or {})
    digest = hashlib.sha256(data).hexdigest()
    existing = await SkillCreatorPackage.get_or_none(source_task_id=task.id, sha256=digest)
    if existing:
        return existing
    record_id = uuid.uuid4().hex
    key = f'packages/{record_id}/skill.zip'
    await asyncio.to_thread(put_file, key, data)
    return await SkillCreatorPackage.create(id=record_id, owner_user_id=user_id, source_task_id=task.id,
        purpose=context['mode'], storage_key=key, sha256=digest, manifest=manifest, parsed_metadata=metadata,
        suggested_context=context.get('suggested_context', {}),
        validation_result=validation, using_db=db)


def validate_report(value, context, output_dir):
    report = EvaluationOutput.model_validate(value).model_dump()
    weights = context['scorecard']['default_weights']
    keys = [row['key'] for row in report['dimensions']]
    if len(set(keys)) != len(keys) or set(keys) != set(weights):
        raise ValueError('评测维度与评分卡不一致')
    verified, denominator, numerator = False, 0, 0
    for row in report['dimensions']:
        if row['verdict'] in ['not_applicable', 'not_verifiable'] and row['score'] is not None:
            raise ValueError('未验证或不适用项目不得伪造分数')
        if row['verdict'] in ['pass', 'fail'] and row['score'] is None:
            raise ValueError('已验证维度缺少评分')
        if row['verdict'] != 'not_applicable':
            denominator += weights[row['key']]
            numerator += weights[row['key']] * (row['score'] or 0)
        verified |= row['score'] is not None
    for relative in report['evidence_files']:
        safe_relative_path(relative)
        file = output_dir / relative
        if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(output_dir.resolve()) or file.stat().st_size > 20 * 1024 * 1024:
            raise ValueError('评测证据文件不存在或无效')
    if report['evaluation_level'] == 'executed' and (not report['test_cases'] or not report['evidence_files']):
        raise ValueError('实际执行评测必须附测试案例及执行证据')
    if report['evaluation_level'] == 'executed':
        trace = context.get('execution_trace', [])
        commands = {item['id'] for item in trace if item.get('command')}
        if not any(item.get('id') in commands and 'result' in item and not item.get('is_error') for item in trace):
            raise ValueError('缺少SDK记录的实际命令执行结果，不能标为执行评测')
    score = round(numerator / denominator, 2) if verified and denominator else None
    thresholds = context['scorecard']['status_thresholds']
    verdict = ('REJECT' if report['critical_failures'] else 'NOT_VERIFIABLE' if score is None else
               'PASS' if score >= thresholds['PASS'] else 'CONDITIONAL' if score >= thresholds['CONDITIONAL'] else 'REJECT')
    if any(row['verdict'] == 'not_verifiable' for row in report['dimensions']) and verdict == 'PASS':
        verdict = 'CONDITIONAL'
    report.update(score=score, verdict=verdict, scorecard=context['scorecard'], target={
        key: value for key, value in context['target'].items() if key not in ['resources', 'skill_markdown']})
    return report


async def register_report(task, value, output_dir, input_dir, user_id, context, db=None):
    existing = await SkillEvaluationReport.get_or_none(source_task_id=task.id).using_db(db)
    if existing:
        return existing
    report = validate_report(value, context, output_dir)
    target = context['target']
    report_id = uuid.uuid4().hex
    snapshot_key = f'reports/{report_id}/snapshot'
    for name, digest in context['target_manifest'].items():
        data = (input_dir / 'target_skill' / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('评测快照发生变化')
        put_file(snapshot_key + '/' + name, data)
    for name in report['evidence_files']:
        put_file(f'reports/{report_id}/evidence/{name}', (output_dir / name).read_bytes())
    report['model'] = task.model
    report['creator_version'] = context['creator_version']
    report['created_at'] = datetime.now().isoformat()
    report['metrics'] = context.get('metrics', {})
    report['execution_trace'] = context.get('execution_trace', [])
    key = f'reports/{report_id}/report.md'
    from types import SimpleNamespace
    display = SimpleNamespace(skill_revision=target['revision'], created_at=report['created_at'])
    metadata = {key: report[key] for key in ['target', 'model', 'creator_version', 'created_at', 'scorecard', 'evaluation_level']}
    metadata['dimension_definitions'] = [{key: item[key] for key in ['key', 'label', 'verdict']} for item in report['dimensions']]
    digest, _ = write_report(key, evaluation_markdown(display, report), metadata)
    return await SkillEvaluationReport.create(id=report_id, owner_user_id=user_id, source_task_id=task.id,
        skill_id=target['skill_id'], skill_version_id=target['skill_version_id'], skill_revision=target['revision'],
        version_label=target['version'], snapshot_key=snapshot_key, manifest_hash=context['manifest_hash'],
        creator_version=context['creator_version'], model=task.model,
        report_key=key, report_hash=digest, schema_version='2', using_db=db)


def file_usage(path):
    if path == 'SKILL.md': return '技能元数据、触发条件及执行指令'
    if path.startswith('scripts/'): return '技能执行脚本'
    if path.startswith('references/'): return '技能参考资料'
    if path.startswith('assets/'): return '模板及静态资源'
    if path.startswith('evals/'): return '初始自测样例'
    return '技能包内文件'


async def package_detail(row):
    return {'id': row.id, 'name': row.parsed_metadata['name'], 'description': row.parsed_metadata['description'],
            'files': [{**item, 'type': Path(item['path']).suffix.lstrip('.').upper() or 'FILE', 'usage': file_usage(item['path'])} for item in row.manifest], 'status': row.status, 'validation': row.validation_result,
            'suggested_context': row.suggested_context or {}, 'imported_skill_id': row.imported_skill_id}


async def creator_results(task_id):
    packages = [await package_detail(row) for row in await SkillCreatorPackage.filter(source_task_id=task_id, purpose='create')]
    return {'packages': packages}


async def report_summary(row):
    data = load_report(row.report_key, row.report_hash)
    return {'id': row.id, 'skill_id': row.skill_id, 'skill_version_id': row.skill_version_id,
            'revision': row.skill_revision, 'version': row.version_label, 'score': data.get('score'),
            'verdict': data.get('verdict', 'NOT_VERIFIABLE'), 'summary': data.get('summary', ''), 'evaluation_level': data.get('evaluation_level', 'structural'),
            'created_at': row.created_at, 'optimizations': [{'status': item.status, 'applied_revision': item.applied_revision,
              'applied_version_id': item.applied_version_id} for item in await SkillOptimizationRecord.filter(report_id=row.id)]}


async def import_package(body, user):
    from applications.wrq.agent.services.skill_class_service import require_available_class
    from applications.wrq.agent.services.skill_import_service import SkillImportService
    from applications.wrq.agent.schemas.skill_import_schema import ImportManifest, ImportFile, ImportConfirm, ImportSelection
    row = await owned_package(body.package_id, user)
    async with in_transaction() as db:
        row = await SkillCreatorPackage.filter(id=row.id).using_db(db).select_for_update().first()
        if row.imported_skill_id:
            return {'skill_id': row.imported_skill_id, 'skill_version_id': row.imported_version_id}
        await DeveloperSkillCrud.lock_name_catalog(db)
        klass = await require_available_class(body.class_id, db, published_snapshot=True)
        from applications.wrq.agent.services.skill_class_service import published_content
        contract = published_content(klass)
        if body.test_stage_id != contract.get('test_stage_id', klass.test_stage_id):
            raise HTTPException(422, '测试阶段与所选技能大类不一致')
        _, _, package_files = await asyncio.to_thread(inspect_package, read_file(row.storage_key, row.sha256))
        row.validation_result = {**check_contract(package_files, contract), 'class_id': body.class_id,
                                 'class_revision': klass.published_revision}
        service = SkillImportService()
        batch = None
        if row.import_batch_id:
            try:
                batch = await service.status(row.import_batch_id, user)
                if batch['expired']:
                    batch = None
            except DeveloperError:
                batch = None
        if batch is None:
            archive = read_file(row.storage_key, row.sha256)
            batch = await service.prepare([UploadFile(filename='generated-skill.zip', file=io.BytesIO(archive))],
                ImportManifest(upload_mode='zip', files=[ImportFile(index=0, path='generated-skill.zip')]), user)
            if len(batch['items']) != 1 or not batch['items'][0]['valid']:
                raise HTTPException(422, '生成包未通过平台导入校验：' + '；'.join(error for item in batch['items'] for error in item['errors']))
            row.import_batch_id, row.import_item_id = batch['import_id'], batch['items'][0]['item_id']
            await row.save(using_db=db, update_fields=['import_batch_id', 'import_item_id'])
        batch = await service.confirm(ImportConfirm(import_id=row.import_batch_id, items=[ImportSelection(
            item_id=row.import_item_id, name=body.name, class_id=body.class_id, application_paso=body.application_paso)]), user)
        item = batch['items'][0]
        if not item['skill_id'] or item['status'] != 'SUCCEEDED':
            raise HTTPException(422, '；'.join(item['errors']) or '导入失败')
        skill = await Skill.get(id=item['skill_id']).using_db(db)
        row.imported_skill_id, row.imported_version_id, row.status = skill.id, skill.current_version_id, 'imported'
        await row.save(using_db=db, update_fields=['imported_skill_id', 'imported_version_id', 'status', 'validation_result'])
    return {'skill_id': row.imported_skill_id, 'skill_version_id': row.imported_version_id}


async def start_optimization(body, user):
    report = await owned_report(body.report_id, user)
    async with in_transaction() as db:
        skill = await DeveloperSkillCrud().get(report.skill_id, user, db)
        previous = await SkillOptimizationRecord.get_or_none(owner_user_id=user.id, client_request_id=body.client_request_id).using_db(db)
        if previous:
            if previous.report_id != report.id:
                raise HTTPException(409, '请求标识已用于其他报告')
            conversation = await ChatConversation.get_or_none(id=previous.conversation_id, user_id=user.id, state=0).using_db(db)
            if not conversation:
                raise HTTPException(409, '优化会话已结束，请重新发起')
            return {'conversation_id': conversation.id, 'prompt': optimization_prompt(skill.name)}
        if skill.current_version_id != report.skill_version_id or skill.current_revision != report.skill_revision:
            raise HTTPException(409, '技能已更新，请评测当前版本后再按报告优化')
        source = load_report(report.report_key, report.report_hash)
        suggestions = source.get('suggestions', [])
        known = {item['id']: item for item in suggestions}
        ids = list(known) if body.direction_ids is None else list(dict.fromkeys(body.direction_ids))
        if set(ids) - set(known):
            raise HTTPException(422, '优化方向不属于当前报告，请刷新后重新选择')
        if not ids and not body.additional_request.strip():
            raise HTTPException(422, '请选择优化方向或填写其他诉求')
        record = await SkillOptimizationRecord.create(owner_user_id=user.id, report_id=report.id,
            skill_id=skill.id, base_version_id=skill.current_version_id, base_revision=skill.current_revision,
            client_request_id=body.client_request_id, using_db=db)
        conversation = await ChatConversation.create(user_id=user.id, title='Skill Creator · 按报告优化', system_skills=['skill-creator'],
            workflow_context={'mode': 'optimize', 'target_skill_id': skill.id, 'report_id': report.id,
                'base_revision': skill.current_revision, 'optimization_id': record.id,
                'direction_ids': ids, 'additional_request': body.additional_request.strip()}, using_db=db)
        record.conversation_id = conversation.id
        await record.save(using_db=db, update_fields=['conversation_id'])
    try:
        await initialize_history(conversation)
    except Exception:
        await SkillOptimizationRecord.filter(id=record.id).update(status='failed')
        raise
    return {'conversation_id': conversation.id, 'prompt': optimization_prompt(skill.name)}


async def apply_optimization(task, package, user, context, db):
    from applications.wrq.agent.schemas.agent_schema import DeveloperSkillForm
    target = context['target']
    await DeveloperSkillCrud.lock_name_catalog(db)
    record = await SkillOptimizationRecord.filter(id=context['optimization_id']).using_db(db).select_for_update().first()
    if record.status == 'applied':
        return
    crud = DeveloperSkillCrud()
    # Authoritative row/revision locks are acquired by save_in_transaction after its
    # knowledge locks, preserving the existing save lock order.
    current = await crud.get(target['skill_id'], user)
    crud.check_revision(current, target['revision'])
    metadata, _, contents = inspect_package(read_file(package.storage_key, package.sha256))
    if metadata['technical_name'] != target['technical_name']:
        raise HTTPException(422, '优化包修改了原技能技术名称，未保存修改')
    # Full-package optimization must not silently discard existing attached resources.
    expected = {resource['path'] for resource in target['resources']}
    if not expected.issubset(contents):
        raise HTTPException(422, '优化包缺少原有资源，未保存修改')
    categories = {item.id: item for item in await ResourceCategory.all().using_db(db)}
    custom = next((item for item in categories.values() if item.code == 'custom' and item.is_enabled), None)
    if not custom:
        raise HTTPException(422, '缺少自定义资源分类，请执行技能导入迁移')
    previous = {resource['path']: resource for resource in target['resources']}
    resources = []
    for name, data in contents.items():
        if name == 'SKILL.md':
            continue
        old = previous.get(name)
        source = await Source.get_or_none(id=old['file_id']).using_db(db) if old else None
        if not source or source.sha256 != hashlib.sha256(data).hexdigest():
            digest = hashlib.sha256(data).hexdigest()
            source, created = await Source.get_or_create(create_user_login_name=user_login_name(user),
                category_id=custom.id, sha256=digest, using_db=db, defaults={'original_name': Path(name).name,
                  'extension': Path(name).suffix.lower(), 'byte_size': len(data),
                  'storage_key': str(stored_path(f'packages/{package.id}/resources/{digest}'))})
            if created:
                put_file(f'packages/{package.id}/resources/{digest}', data)
        category = categories.get(source.category_id, custom)
        resources.append({'fileId': source.id, 'category': category.name, 'relativePath': name,
                          'usage': old.get('usage', '') if old else 'AI优化生成资源'})
    form = DeveloperSkillForm(name=target['name'], class_id=target['class_id'], application_paso=target['application_paso'],
        technical_name=target['technical_name'], description=metadata['description'], instructions=metadata['instructions'],
        compatibility=metadata['compatibility'], resource_usage=target['resource_usage'] or '资源见附件',
        resource_ids=target['knowledge_ids'], uploaded_resources=resources,
        skill_markdown=contents['SKILL.md'].decode('utf-8-sig'), expected_revision=target['revision'])
    definitions = []
    try:
        skill = await crud.save_in_transaction(current.id, user, form, db, artifacts=definitions, definition=True)
    except BaseException:
        from applications.wrq.markdown_storage import discard_markdown
        for key in definitions:
            discard_markdown(key)
        raise
    record.package_id, record.task_id, record.status = package.id, task.id, 'applied'
    record.applied_version_id, record.applied_revision = skill.current_version_id, skill.current_revision
    record.applied_at = datetime.now()
    await record.save(using_db=db)


def export_report_html(report, data):
    escape = lambda value: html.escape(str(value))
    rows = ''.join(f'<tr><td>{escape(d["label"])}</td><td>{escape(d["score"] if d["score"] is not None else "未验证／不适用")}</td><td>{escape(d["verdict"])}</td><td>{escape(chr(10).join(d["evidence"]))}</td></tr>' for d in data['dimensions'])
    section = lambda title, values: '<h2>' + escape(title) + '</h2><ul>' + ''.join('<li>' + escape(finding_text(value)) + '</li>' for value in values) + '</ul>'
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Skill评测报告</title>'
        '<style>body{font:16px/1.7 sans-serif;max-width:1100px;margin:40px auto;padding:20px;color:#17233d}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd7e5;padding:10px;white-space:pre-wrap}li{white-space:pre-wrap}</style>'
        f'<h1>{escape(data["target"]["name"])} · 评测报告</h1><p>修订 {report.skill_revision} · {escape(report.created_at)} · {escape(report.model)}</p>'
        f'<p>总分：{escape(data.get("score") if data.get("score") is not None else "未验证")} · {escape(data.get("verdict", "未验证"))}</p><p>{escape(data.get("summary", ""))}</p>'
        '<table><tr><th>维度</th><th>分数</th><th>结论</th><th>证据</th></tr>' + rows + '</table>' +
        section('问题', data['issues']) + section('优化建议', data['suggestions']) + section('未验证事项和限制', data['limitations']) +
        section('严重问题', data['critical_failures']) + section('执行证据文件', data['evidence_files']) +
        '<h2>测试案例与实际结果</h2><pre>' + escape(json.dumps(data['test_cases'], ensure_ascii=False, indent=2)) + '</pre>' +
        '<h2>SDK执行记录</h2><pre>' + escape(json.dumps(data.get('execution_trace', []), ensure_ascii=False, indent=2)) + '</pre>' +
        '<h2>运行指标</h2><pre>' + escape(json.dumps(data.get('metrics', {}), ensure_ascii=False, indent=2)) + '</pre></html>').encode('utf-8')
