import asyncio
from pathlib import Path
import shutil
import zipfile
from fastapi import APIRouter, Query, File, Form, UploadFile, HTTPException
from starlette.responses import Response
from core.responses import SuccessResponse
from services import DependAuth
from configure import PROJECT_CONFIG
from applications.chat.schemas.creator_schema import CreatorOpen, CreatorImport, QuestionAnswer
from applications.chat.schemas.creator_schema import CreatorSaveText, CreatorSaveWord, CreatorSaveSheet
from applications.chat.services import creator_files
from applications.chat.services import creator_service as service
from applications.chat.services.creator_storage import builtin_info
from applications.chat.services.user_questions import owned_question, pending_questions, submit_answer
from applications.chat.services.attachments import save_uploads
from applications.wrq.http import WrqRoute

creator_router = APIRouter(route_class=WrqRoute)
question_router = APIRouter()
ID = r'^[0-9a-f]{32}$'


@creator_router.get('/config', summary='Skill Creator-查询内置技能配置')
async def config(user=DependAuth):
    info = await asyncio.to_thread(builtin_info)
    return SuccessResponse(data={'enabled': PROJECT_CONFIG.SKILL_CREATOR_ENABLED, 'id': info['id'], 'name': info['name'], 'version': info['version']})


@creator_router.post('/open', summary='Skill Creator-打开新建技能会话')
async def open_workflow(body: CreatorOpen, user=DependAuth):
    return SuccessResponse(data=await service.open_creator(body, user))


@creator_router.get('/package/detail', summary='Skill Creator-查看生成包清单及已确认的导入信息')
async def package_detail(package_id: str = Query(pattern=ID), user=DependAuth):
    return SuccessResponse(data=await service.package_detail(await service.owned_package(package_id, user)))


@creator_router.get('/package/file/detail', summary='Skill Creator-使用现有产出物格式预览包内文件')
async def file_detail(package_id: str = Query(pattern=ID), file_key: str = Query(min_length=1, max_length=255), user=DependAuth):
    row = await service.owned_package(package_id, user)
    return SuccessResponse(data=await asyncio.to_thread(creator_files.preview_file, row, file_key))


@creator_router.get('/package/file/sheet', summary='Skill Creator-分页预览包内工作表')
async def file_sheet(package_id: str = Query(pattern=ID), file_key: str = Query(min_length=1, max_length=255),
                     package_hash: str = Query(pattern=r'^[0-9a-f]{64}$'), base_hash: str = Query(pattern=r'^[0-9a-f]{64}$'),
                     sheet_index: int = Query(ge=0), offset: int = Query(0, ge=0), column_offset: int = Query(0, ge=0),
                     limit: int = Query(25, ge=1, le=100), column_limit: int = Query(20, ge=1, le=100), user=DependAuth):
    row = await service.owned_package(package_id, user)
    return SuccessResponse(data=await asyncio.to_thread(creator_files.preview_sheet, row, file_key, package_hash,
        base_hash, sheet_index, offset, column_offset, limit, column_limit))


@creator_router.post('/package/file/save-content', summary='Skill Creator-保存包内文件并持久化更新后的ZIP')
async def save_file(body: CreatorSaveText | CreatorSaveWord | CreatorSaveSheet, user=DependAuth):
    return SuccessResponse(data=await creator_files.save_file(body, user))


@creator_router.get('/package/file', summary='Skill Creator-预览或下载包内文件')
async def package_file(package_id: str = Query(pattern=ID), file_key: str = Query(min_length=1, max_length=255),
                       download: bool = Query(False), user=DependAuth):
    row = await service.owned_package(package_id, user)
    from common.skill_validation import read_archive
    try:
        files = await asyncio.to_thread(lambda: read_archive(creator_files.package_bytes(row)))
    except (ValueError, zipfile.BadZipFile):
        raise HTTPException(422, "技能包结构损坏，请下载原始ZIP查看") from None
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
    data = await asyncio.to_thread(creator_files.package_bytes, row)
    return Response(data, media_type='application/zip', headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote('Skill包_' + row.parsed_metadata['name'] + '.zip'),
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


@creator_router.post('/package/import', summary='Skill Creator-将生成技能导入本人草稿')
async def import_package(body: CreatorImport, user=DependAuth):
    return SuccessResponse(data=await service.import_package(body, user))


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
