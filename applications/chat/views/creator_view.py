import asyncio
import json
from pathlib import Path
import shutil
from typing import Literal
from fastapi import APIRouter, Query, File, Form, UploadFile, HTTPException
from starlette.responses import Response
from core.responses import SuccessResponse
from services import DependAuth
from configure import PROJECT_CONFIG
from applications.chat.schemas.creator_schema import CreatorOpen, CreatorImport, QuestionAnswer, OptimizeInput, OptimizationApply
from applications.chat.services import creator_service as service
from applications.chat.services.creator_storage import builtin_info, read_file
from applications.chat.services.user_questions import owned_question, pending_questions, submit_answer
from applications.chat.services.attachments import save_uploads
from applications.wrq.agent.services.developer_skill_crud import DeveloperSkillCrud
from applications.chat.models.creator_model import SkillEvaluationReport
from applications.wrq.http import WrqRoute

creator_router = APIRouter(route_class=WrqRoute)
question_router = APIRouter()
# Deferred routes are deliberately not mounted in this release.
deferred_router = APIRouter(route_class=WrqRoute)
ID = r'^[0-9a-f]{32}$'


@creator_router.get('/config', summary='Skill Creator-查询内置技能配置')
async def config(user=DependAuth):
    info = await asyncio.to_thread(builtin_info)
    return SuccessResponse(data={'enabled': PROJECT_CONFIG.SKILL_CREATOR_ENABLED, 'id': info['id'], 'name': info['name'], 'version': info['version']})


@creator_router.post('/open', summary='Skill Creator-打开新建技能会话')
async def open_workflow(body: CreatorOpen, user=DependAuth):
    return SuccessResponse(data=await service.open_creator(body, user))


@creator_router.get('/package/detail', summary='Skill Creator-查看生成包文件清单')
async def package_detail(package_id: str = Query(pattern=ID), user=DependAuth):
    return SuccessResponse(data=await service.package_detail(await service.owned_package(package_id, user)))


@creator_router.get('/package/file', summary='Skill Creator-预览或下载包内文件')
async def package_file(package_id: str = Query(pattern=ID), file_key: str = Query(min_length=1, max_length=255),
                       download: bool = Query(False), user=DependAuth):
    row = await service.owned_package(package_id, user)
    _, _, files = await asyncio.to_thread(service.inspect_package, read_file(row.storage_key, row.sha256))
    if file_key not in files:
        raise HTTPException(404, '文件不存在')
    data = files[file_key]
    if download:
        from urllib.parse import quote
        return Response(data, media_type='application/octet-stream', headers={
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(file_key.split('/')[-1]),
            'X-Content-Type-Options': 'nosniff'})
    if len(data) > 1024 * 1024:
        return SuccessResponse(data={'path': file_key, 'text': None, 'reason': '文件较大，请下载查看'})
    try:
        text = data.decode('utf-8-sig')
        if '\x00' in text:
            raise UnicodeError()
    except UnicodeError:
        return SuccessResponse(data={'path': file_key, 'text': None, 'reason': '该格式请下载查看'})
    return SuccessResponse(data={'path': file_key, 'text': text})


@creator_router.get('/package/download', summary='Skill Creator-下载完整ZIP技能包')
async def package_download(package_id: str = Query(pattern=ID), user=DependAuth):
    from urllib.parse import quote
    row = await service.owned_package(package_id, user)
    data = await asyncio.to_thread(read_file, row.storage_key, row.sha256)
    return Response(data, media_type='application/zip', headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote('Skill包_' + row.parsed_metadata['name'] + '.zip'),
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


@creator_router.post('/package/import', summary='Skill Creator-将生成技能导入本人草稿')
async def import_package(body: CreatorImport, user=DependAuth):
    return SuccessResponse(data=await service.import_package(body, user))


@deferred_router.get('/evaluation/list', summary='Skill Creator-查询当前版本评测状态和历史报告')
async def reports(skill_id: int = Query(gt=0, le=2147483647), user=DependAuth):
    skill = await DeveloperSkillCrud().get(skill_id, user)
    from applications.wrq.agent.models.agent_model import SkillForm, SkillVersion, DeveloperSkillClass
    from applications.wrq.agent.services.skill_class_service import published_content
    form = await SkillForm.get(skill_version_id=skill.current_version_id)
    version = await SkillVersion.get(id=skill.current_version_id)
    klass = await DeveloperSkillClass.get_or_none(id=form.skill_class_id)
    rows = await SkillEvaluationReport.filter(owner_user_id=user.id, skill_id=skill_id).order_by('-created_at', '-id')
    return SuccessResponse(data={'skill': {'name': skill.name, 'version': version.version,
        'class_name': published_content(klass).get('name', '') if klass else '', 'application_paso': form.application_paso},
        'current_version_id': skill.current_version_id, 'current_revision': skill.current_revision,
        'evaluated': any(row.skill_version_id == skill.current_version_id and row.skill_revision == skill.current_revision for row in rows),
        'items': [await service.report_summary(row) for row in rows]})


@deferred_router.get('/evaluation/detail', summary='Skill Creator-查看不可变评测报告')
async def report_detail(report_id: str = Query(pattern=ID), user=DependAuth):
    row = await service.owned_report(report_id, user)
    return SuccessResponse(data={**await service.report_summary(row), 'report': service.load_report(row.report_key, row.report_hash)})


@deferred_router.get('/evaluation/export', summary='Skill Creator-导出HTML评测报告')
async def report_export(report_id: str = Query(pattern=ID), format: Literal['html', 'markdown'] = 'html', user=DependAuth):
    row = await service.owned_report(report_id, user)
    if format == 'markdown':
        contents = read_file(row.report_key, row.report_hash) if row.report_key.endswith('.md') else service.evaluation_markdown(row, service.load_report(row.report_key, row.report_hash))
        return Response(contents, media_type='text/markdown', headers={
            'Content-Disposition': f'attachment; filename="skill-evaluation-{row.id}.md"', 'X-Content-Type-Options': 'nosniff'})
    contents = service.export_report_html(row, service.load_report(row.report_key, row.report_hash))
    return Response(contents, media_type='text/html', headers={
        'Content-Disposition': f'attachment; filename="skill-evaluation-{row.id}.html"',
        'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'"})


@deferred_router.post('/optimization/start', summary='Skill Creator-依据报告优化当前技能草稿')
async def optimize(body: OptimizeInput, user=DependAuth):
    return SuccessResponse(data=await service.start_optimization(body, user))


@deferred_router.get('/optimization/detail', summary='Skill Creator-查看优化报告和文件差异')
async def optimization_detail(optimization_id: str = Query(pattern=ID), user=DependAuth):
    from applications.chat.services.creator_optimization import owned_optimization, optimization_summary
    row = await owned_optimization(optimization_id, user)
    if not row.report_key:
        raise HTTPException(409, '优化报告尚未生成')
    return SuccessResponse(data={**await optimization_summary(row), 'report': service.load_report(row.report_key, row.report_hash)})


@deferred_router.get('/optimization/export', summary='Skill Creator-下载Markdown优化报告')
async def optimization_export(optimization_id: str = Query(pattern=ID), user=DependAuth):
    from applications.chat.services.creator_optimization import owned_optimization
    row = await owned_optimization(optimization_id, user)
    if not row.report_key:
        raise HTTPException(409, '优化报告尚未生成')
    return Response(read_file(row.report_key, row.report_hash), media_type='text/markdown', headers={
        'Content-Disposition': f'attachment; filename="skill-optimization-{row.id}.md"', 'X-Content-Type-Options': 'nosniff'})


@deferred_router.post('/optimization/apply', summary='Skill Creator-用户确认保存优化内容并回到草稿')
async def optimization_apply(body: OptimizationApply, user=DependAuth):
    from applications.chat.services.creator_optimization import apply_saved_optimization
    return SuccessResponse(data=await apply_saved_optimization(body.optimization_id, user))


@question_router.get('/list', summary='悬浮窗-查询当前任务的澄清问题')
async def questions(task_id: int = Query(gt=0), user=DependAuth):
    from applications.chat.views.chat_view import require_task
    await require_task(task_id, user)
    return SuccessResponse(data=await pending_questions(task_id))


@question_router.post('/answer', summary='悬浮窗-提交澄清答案并恢复原任务')
async def answer(body: QuestionAnswer, user=DependAuth):
    return SuccessResponse(data=await submit_answer(body, user))


@question_router.post('/answer-with-files', summary='悬浮窗-提交澄清答案和补充附件')
async def answer_with_files(answer: str = Form(..., max_length=50000), files: list[UploadFile] = File(...), user=DependAuth):
    from pydantic import ValidationError
    try:
        body = QuestionAnswer.model_validate_json(answer)
    except ValidationError:
        raise HTTPException(422, '澄清答案格式无效') from None
    row, task = await owned_question(body.question_id, user)
    if row.status != 'pending' or task.status != 'waiting_input' or not task.workspace_key:
        raise HTTPException(409, '问题已提交或不再等待回答')
    root = Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve()
    workspace = (root / task.workspace_key).resolve()
    if not workspace.is_relative_to(root / 'chat_work') or not workspace.is_dir():
        raise HTTPException(409, '任务执行目录已失效，请重新发起任务')
    directory = await save_uploads(files)
    target = workspace / 'input' / 'questions' / row.id
    adopted = False
    try:
        if target.exists():
            raise HTTPException(409, '附件已提交，请刷新问题')
        target.parent.mkdir(exist_ok=True, mode=0o755)
        target.mkdir()
        adopted = True
        await asyncio.to_thread(shutil.copytree, directory, target, dirs_exist_ok=True)
        target.chmod(0o755)
        refs = []
        for path in target.rglob('*'):
            path.chmod(0o755 if path.is_dir() else 0o644)
            if path.is_file():
                refs.append({'file_name': path.name, 'path': '/input/questions/' + row.id + '/' + path.relative_to(target).as_posix()})
        result = await submit_answer(body, user, refs)
        return SuccessResponse(data=result)
    except BaseException:
        if adopted and target.is_dir() and target.resolve().is_relative_to(workspace / 'input/questions'):
            shutil.rmtree(target)
        raise
    finally:
        if directory.exists():
            shutil.rmtree(directory)
