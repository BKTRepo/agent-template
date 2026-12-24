"""Creator workflows reuse skill versions/import/save contracts, never write fake skills."""
import asyncio
import hashlib
import io
from pathlib import Path
import shutil
import uuid
import zipfile
from fastapi import HTTPException, UploadFile
from tortoise.transactions import in_transaction
from applications.chat.models.chat_model import ChatConversation
from applications.chat.models.creator_model import SkillCreatorPackage
from applications.wrq.agent.models.agent_model import Skill, SkillVersion, SkillForm, DeveloperSkillClass, TestStage
from applications.wrq.agent.services.developer_skill_crud import DeveloperSkillCrud, DeveloperError
from applications.wrq.agent.services.skill_definition import parse_definition
from services.generation_errors import public_chat_error
from .creator_storage import BUILTIN_ROOT, builtin_info, put_file, read_file, json_bytes
from .creator_context import extract_context, resolve_context, package_suggestions
from .creator_files import current_package, package_bytes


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
    from applications.wrq.agent.services.skill_class_service import class_options, stage_options
    classes, stages = await class_options(), await stage_options()
    result = {'mode': 'create', 'creator_version': info['version'],
              'available_skill_classes': classes, 'available_test_stages': stages,
              'suggested_context': await resolve_context(flow.get('suggested_context', {}), classes, stages)}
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
    from applications.chat.models.chat_model import ChatTask
    ids = await ChatTask.filter(conversation_id=conversation.id, generation=conversation.generation).values_list('id', flat=True)
    previous = await SkillCreatorPackage.filter(source_task_id__in=ids, owner_user_id=user.id,
        imported_skill_id__isnull=True).order_by('-created_at').first() if ids else None
    if previous:
        result['previous_package'] = {'storage_key': previous.storage_key, 'sha256': previous.sha256}
    return result


def stage_creator(context, input_dir):
    if not context:
        return
    if context.get('mode') != 'create':
        raise RuntimeError('本期暂不开放技能评测和优化')
    if builtin_info()['version'] != context['creator_version']:
        raise RuntimeError('Skill Creator 已更新，请重新发起任务')
    shutil.copytree(BUILTIN_ROOT, input_dir / 'system_skills/skill-creator',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    # Mount the platform's pure-Python parser dependencies read-only. Existing offline
    # sandbox images need no rebuild, network downloads, or model-managed pip install.
    from importlib import import_module
    for name in ('yaml', 'markdown_it', 'mdurl'):
        source = Path(import_module(name).__file__).parent
        shutil.copytree(source, input_dir / 'validator_runtime' / name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyd', '*.so'))
    from common.skill_validation import rules_markdown
    skill_doc = input_dir / 'system_skills/skill-creator/SKILL.md'
    document = skill_doc.read_text(encoding='utf-8-sig')
    import re
    document = re.sub(r'<!-- platform-format:start -->.*?<!-- platform-format:end -->', lambda _: rules_markdown(), document, flags=re.S)
    skill_doc.write_text(document, encoding='utf-8')
    if context.get('previous_package'):
        previous = context['previous_package']
        (input_dir / 'previous-skill.zip').write_bytes(read_file(previous['storage_key'], previous['sha256']))
    (input_dir / 'creator_context.json').write_bytes(json_bytes(context))


def inspect_package(data, *, allow_invalid=False):
    """Keep safe file listing even when metadata is invalid; import always uses strict mode."""
    from common.skill_validation import read_archive, validate_files
    errors, files = [], {}
    header, body = {}, ''
    try:
        files = read_archive(data)
        header, body = validate_files(files)
    except (ValueError, UnicodeError, zipfile.BadZipFile, RuntimeError, RecursionError) as exc:
        if not allow_invalid:
            raise ValueError(str(exc)) from exc
        errors.append(str(exc))
    manifest = [{'path': name, 'size': len(value), 'sha256': hashlib.sha256(value).hexdigest()}
                for name, value in files.items()]
    metadata = header.get('metadata')
    name = metadata.get('display_name') if isinstance(metadata, dict) else None
    return {'name': name if isinstance(name, str) and name.strip() else header.get('name', 'generated-skill'),
            'technical_name': header.get('name', 'generated-skill'), 'description': header.get('description', ''),
            'instructions': body, 'compatibility': header.get('compatibility', ''),
            'format_errors': errors, 'suggested_context': extract_context(header, body)}, manifest, files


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


async def register_package(task, data, user_id, context, db=None):
    if context.get('mode') != 'create':
        raise HTTPException(409, '本期仅支持生成新技能包')
    metadata, manifest, files = await asyncio.to_thread(inspect_package, data, allow_invalid=True)
    suggested = await package_suggestions(task, user_id, metadata['suggested_context'], context.get('suggested_context', {}))
    metadata['context_resolved'] = True
    validation = {'format_valid': not metadata['format_errors'], 'contract_verified': False,
                  'errors': metadata['format_errors'], 'repair_attempts': context.get('format_validation', {}).get('repair_attempts', 0)}
    digest = hashlib.sha256(data).hexdigest()
    existing = await SkillCreatorPackage.get_or_none(source_task_id=task.id, sha256=digest)
    if existing:
        return existing
    record_id = uuid.uuid4().hex
    key = f'packages/{record_id}/skill.zip'
    await asyncio.to_thread(put_file, key, data)
    return await SkillCreatorPackage.create(id=record_id, owner_user_id=user_id, source_task_id=task.id,
        purpose=context['mode'], storage_key=key, sha256=digest, manifest=manifest, parsed_metadata=metadata,
        suggested_context=suggested,
        validation_result=validation, status='ready' if validation['format_valid'] else 'invalid', using_db=db)


def file_usage(path):
    if path == 'SKILL.md': return '技能元数据、触发条件及执行指令'
    if path.startswith('scripts/'): return '技能执行脚本'
    if path.startswith('references/'): return '技能参考资料'
    if path.startswith('assets/'): return '模板及静态资源'
    if path.startswith('evals/'): return '初始自测样例'
    return '技能包内文件'


async def package_detail(row):
    if row.parsed_metadata.get('context_resolved'):
        suggested = await resolve_context(row.suggested_context or {})
    else:
        suggested = await legacy_package_context(row)
    current = current_package(row)
    metadata, validation = current['metadata'], current['validation'] or {}
    if validation.get('runtime_error'):
        validation = {**validation, 'runtime_error': public_chat_error(validation['runtime_error'])}
    status = 'imported' if row.imported_skill_id else 'ready' if validation.get('format_valid') else 'invalid'
    return {'id': row.id, 'name': metadata['name'], 'description': metadata['description'],
            'revision': current.get('revision', 0), 'package_hash': current['sha256'],
            'files': [{**item, 'type': Path(item['path']).suffix.lstrip('.').upper() or 'FILE', 'usage': file_usage(item['path'])} for item in current['manifest']], 'status': status, 'validation': validation,
            'suggested_context': suggested, 'imported_skill_id': row.imported_skill_id,
            'imported_version_id': row.imported_version_id, 'imported_context': await imported_package_context(row)}


async def imported_package_context(row):
    """Actual import receipt, independent of AI hints and later skill edits."""
    if not row.imported_skill_id:
        return None
    snapshot = row.parsed_metadata.get('imported_context')
    if isinstance(snapshot, dict):
        return snapshot
    # Read-only compatibility for existing imported packages. Never substitute
    # the current editable revision or model suggestions for a missing receipt.
    version = await SkillVersion.get_or_none(id=row.imported_version_id, skill_id=row.imported_skill_id)
    form = await SkillForm.get_or_none(skill_version_id=version.id) if version else None
    if not form:
        return {}
    klass = await DeveloperSkillClass.get_or_none(id=form.skill_class_id)
    from applications.wrq.agent.services.skill_class_service import published_content
    contract = published_content(klass) if klass else {}
    imported_revision = (row.validation_result or {}).get('class_revision')
    # If the class has since been republished, its new stage is not evidence of
    # the old import's stage. Keep an unknown historical field explicit.
    same_revision = klass and imported_revision == klass.published_revision
    stage_id = contract.get('test_stage_id') if same_revision else None
    stage = await TestStage.get_or_none(id=stage_id) if stage_id else None
    return {'name': form.name, 'application_paso': form.application_paso,
            'class_id': form.skill_class_id, 'class_name': contract.get('name') or (klass.name if klass else None),
            'test_stage_id': stage_id, 'test_stage_name': stage.name if stage else None}


async def legacy_package_context(row):
    hints = row.parsed_metadata.get('suggested_context')
    if hints is None:
        # Read-only compatibility for previously generated packages; no data migration.
        try:
            def read_hints():
                with zipfile.ZipFile(io.BytesIO(package_bytes(row))) as archive:
                    definitions = [item for item in archive.infolist() if item.filename.split('/')[-1] == 'SKILL.md']
                    if len(definitions) != 1 or definitions[0].file_size > 20 * 1024 * 1024:
                        return {}
                    header, body = parse_definition(archive.read(definitions[0]).decode('utf-8-sig'))
                    return extract_context(header, body)
            hints = await asyncio.to_thread(read_hints)
        except (OSError, ValueError, DeveloperError, HTTPException, zipfile.BadZipFile):
            hints = {}
    from applications.chat.models.chat_model import ChatTask
    task = await ChatTask.get_or_none(id=row.source_task_id)
    return (await package_suggestions(task, row.owner_user_id, hints, row.suggested_context or {})
            if task else await resolve_context({**hints, **(row.suggested_context or {})}))


async def creator_results(task_id):
    packages = [await package_detail(row) for row in await SkillCreatorPackage.filter(source_task_id=task_id, purpose='create')]
    return {'packages': packages}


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
        try:
            _, _, package_files = await asyncio.to_thread(inspect_package, package_bytes(row))
        except ValueError as exc:
            raise HTTPException(422, '技能包格式未通过校验：' + str(exc)) from None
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
            archive = package_bytes(row)
            batch = await service.prepare([UploadFile(filename='generated-skill.zip', file=io.BytesIO(archive))],
                ImportManifest(upload_mode='zip', files=[ImportFile(index=0, path='generated-skill.zip')]), user)
            if len(batch['items']) != 1 or not batch['items'][0]['valid']:
                raise HTTPException(422, '生成包未通过平台导入校验：' + '；'.join(error for item in batch['items'] for error in item['errors']))
            row.import_batch_id, row.import_item_id = batch['import_id'], batch['items'][0]['item_id']
            await row.save(using_db=db, update_fields=['import_batch_id', 'import_item_id'])
        batch = await service.confirm(ImportConfirm(import_id=row.import_batch_id, items=[ImportSelection(
            item_id=row.import_item_id, name=body.name, class_id=body.class_id, application_paso=body.application_paso)]), user,
            change_source='skill_creator')
        item = batch['items'][0]
        if not item['skill_id'] or item['status'] != 'SUCCEEDED':
            raise HTTPException(422, '；'.join(item['errors']) or '导入失败')
        skill = await Skill.get(id=item['skill_id']).using_db(db)
        row.imported_skill_id, row.imported_version_id, row.status = skill.id, skill.current_version_id, 'imported'
        form = await SkillForm.get(skill_version_id=skill.current_version_id).using_db(db)
        stage = await TestStage.get_or_none(id=body.test_stage_id).using_db(db)
        if isinstance(row.parsed_metadata.get('saved_package'), dict):
            row.parsed_metadata = {**row.parsed_metadata, 'saved_package': {
                **row.parsed_metadata['saved_package'], 'validation': row.validation_result}}
        row.parsed_metadata = {**row.parsed_metadata, 'imported_context': {
            'name': form.name, 'application_paso': form.application_paso,
            'class_id': form.skill_class_id, 'class_name': contract.get('name') or klass.name,
            'test_stage_id': body.test_stage_id, 'test_stage_name': stage.name if stage else None,
        }}
        await row.save(using_db=db, update_fields=['imported_skill_id', 'imported_version_id', 'status', 'validation_result', 'parsed_metadata'])
    return {'skill_id': row.imported_skill_id, 'skill_version_id': row.imported_version_id}
