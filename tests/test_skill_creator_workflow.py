"""Creator integration tests use an isolated SQLite DB and temporary files only."""
import asyncio
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import zipfile
import httpx

from fastapi import HTTPException
from tortoise import Tortoise
from tortoise.transactions import in_transaction
from configure import PROJECT_CONFIG
from applications.user.models.user_model import User
from applications.chat.models.chat_model import ChatConversation, ChatMessage, ChatTask
from applications.chat.models.creator_model import ChatUserQuestion, SkillCreatorPackage
from applications.chat.services import creator_service as creator
from applications.chat.services.creator_storage import builtin_info, read_file, stored_path
from applications.chat.services import user_questions as questions
from applications.chat.schemas.creator_schema import CreatorOpen, CreatorImport, QuestionAnswer
from applications.wrq.agent.models.agent_model import Skill, SkillForm, SkillResourceBinding, ResourceCategory, DeveloperSkillClass, TestStage
from applications.wrq.agent.services.developer_skill_crud import DeveloperSkillCrud, DeveloperError

RAW = b'---\nname: creator-sample\ndescription: |\n  Test description\ncompatibility: Python 3\n---\n\n# Instructions\nRead [data](references/sample.txt).\n'


def archive(raw=RAW, include_resource=True):
    result = io.BytesIO()
    with zipfile.ZipFile(result, 'w') as target:
        target.writestr('creator-sample/SKILL.md', raw)
        if include_resource:
            target.writestr('creator-sample/references/sample.txt', b'example')
    return result.getvalue()


class CreatorWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def edit_creator_file(self, row, key, text):
        from applications.chat.services import creator_files
        from applications.chat.schemas.creator_schema import CreatorSaveText
        await row.refresh_from_db()
        detail = creator_files.preview_file(row, key)
        return await creator_files.save_file(CreatorSaveText(package_id=row.id, file_key=key,
            package_hash=detail['package_hash'], base_hash=detail['base_hash'], text=text), self.user)

    async def test_saved_package_export_and_import_share_latest_bytes_and_keep_original(self):
        from applications.chat.services import creator_files
        from common.skill_validation import read_archive
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        original_zip = read_file(row.storage_key, row.sha256)
        first = await self.edit_creator_file(row, 'references/sample.txt', 'saved resource')
        second = await self.edit_creator_file(row, 'SKILL.md', RAW.decode() + '\nSaved instructions.\n')
        self.assertEqual(first['package']['revision'], 1)
        self.assertEqual(second['package']['revision'], 2)
        await row.refresh_from_db()
        files = read_archive(creator_files.package_bytes(row))
        self.assertEqual(files['references/sample.txt'], b'saved resource')
        self.assertIn(b'Saved instructions.', files['SKILL.md'])
        self.assertEqual(read_file(row.storage_key, row.sha256), original_zip)
        self.assertEqual(await SkillCreatorPackage.filter(source_task_id=self.task.id).count(), 1)
        # Import's preparation cache must point to the current saved ZIP.
        row.import_batch_id = 'f' * 32
        row.import_item_id = 'e' * 32
        await row.save(update_fields=['import_batch_id', 'import_item_id'])
        await self.edit_creator_file(row, 'references/sample.txt', 'latest resource')
        await row.refresh_from_db()
        self.assertIsNone(row.import_batch_id)
        result = await creator.import_package(CreatorImport(package_id=row.id, name='Edited skill',
            class_id=1, application_paso='app', test_stage_id=1), self.user)
        skill = await Skill.get(id=result['skill_id'])
        form = await SkillForm.get(skill_version_id=skill.current_version_id)
        self.assertIn('Saved instructions.', form.instructions)
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import creator_router
        app = FastAPI(); app.include_router(creator_router, prefix='/skills/creator')
        app.dependency_overrides[DependAuth.dependency] = lambda: self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/skills/creator/package/download', params={'package_id': row.id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(read_archive(response.content)['references/sample.txt'], b'latest resource')

    async def test_invalid_skill_metadata_is_saved_and_exportable_without_import(self):
        from applications.chat.services import creator_files
        from common.skill_validation import read_archive
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        row.validation_result = {**row.validation_result, 'runtime_error': 'original sandbox failure'}
        await row.save(update_fields=['validation_result'])
        invalid = RAW.decode().replace('compatibility: Python 3', 'compatibility: [Python, Docker]')
        result = await self.edit_creator_file(row, 'SKILL.md', invalid)
        self.assertFalse(result['package']['validation']['format_valid'])
        self.assertEqual(result['package']['validation']['runtime_error'], '生成失败，请稍后重试。如多次失败，请联系管理员。')
        await row.refresh_from_db()
        self.assertEqual(row.validation_result['runtime_error'], 'original sandbox failure')
        self.assertEqual(read_archive(creator_files.package_bytes(row))['SKILL.md'].decode(), invalid)
        with self.assertRaises(HTTPException) as exc:
            await creator.import_package(CreatorImport(package_id=row.id, name='Invalid skill',
                class_id=1, application_paso='app', test_stage_id=1), self.user)
        self.assertEqual(exc.exception.status_code, 422)
        await self.edit_creator_file(row, 'SKILL.md', RAW.decode())
        await row.refresh_from_db()
        self.assertTrue((await creator.package_detail(row))['validation']['format_valid'])

    async def test_file_edit_conflict_and_storage_failure_leave_saved_package_intact(self):
        from applications.chat.services import creator_files
        from applications.chat.schemas.creator_schema import CreatorSaveText
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        before = creator_files.preview_file(row, 'SKILL.md')
        stale = CreatorSaveText(package_id=row.id, file_key='SKILL.md', package_hash=before['package_hash'],
            base_hash=before['base_hash'], text=RAW.decode() + '\nStale change')
        await self.edit_creator_file(row, 'references/sample.txt', 'new resource')
        with self.assertRaises(HTTPException) as exc:
            await creator_files.save_file(stale, self.user)
        self.assertEqual(exc.exception.status_code, 409)
        await row.refresh_from_db()
        saved_hash = creator_files.current_package(row)['sha256']
        with patch.object(creator_files, 'put_file', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                await self.edit_creator_file(row, 'SKILL.md', RAW.decode() + '\nFailed write')
        await row.refresh_from_db()
        self.assertEqual(creator_files.current_package(row)['sha256'], saved_hash)
        self.assertEqual(creator_files.preview_file(row, 'SKILL.md')['text'], RAW.decode())

    async def test_editing_imported_package_does_not_modify_skill_or_import_receipt(self):
        from applications.chat.services import creator_files
        row, body, skill = await self.make_skill()
        await row.refresh_from_db()
        original = await creator.package_detail(row)
        version, revision, status = skill.current_version_id, skill.current_revision, skill.display_status
        result = await self.edit_creator_file(row, 'SKILL.md', RAW.decode() + '\nExport-only edit')
        self.assertEqual(result['package']['imported_context'], original['imported_context'])
        self.assertEqual(result['package']['status'], 'imported')
        await skill.refresh_from_db()
        self.assertEqual((skill.current_version_id, skill.current_revision, skill.display_status), (version, revision, status))
        self.assertNotIn('Export-only edit', (await SkillForm.get(skill_version_id=version)).instructions)
        self.assertEqual((await creator.import_package(body, self.user))['skill_version_id'], version)
        await row.refresh_from_db()
        self.assertIn('Export-only edit', creator_files.preview_file(row, 'SKILL.md')['text'])

    async def test_creator_file_http_permissions_unsupported_format_and_save_contract(self):
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import creator_router
        data = io.BytesIO(archive())
        with zipfile.ZipFile(data, 'a') as target:
            target.writestr('creator-sample/scripts/run.py', b'print("before")\n')
            target.writestr('creator-sample/assets/unknown.bin', b'\x00\x01')
        row = await creator.register_package(self.task, data.getvalue(), self.user.id, {'mode': 'create'})
        app = FastAPI(); app.include_router(creator_router, prefix='/skills/creator')
        app.dependency_overrides[DependAuth.dependency] = lambda: self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            query = {'package_id': row.id, 'file_key': 'scripts/run.py'}
            response = await client.get('/skills/creator/package/file/detail', params=query)
            self.assertEqual(response.status_code, 200)
            detail = response.json()['data']; self.assertEqual(detail['editor'], 'text')
            body = {**query, 'package_hash': detail['package_hash'], 'base_hash': detail['base_hash'], 'text': 'print("after")\n'}
            response = await client.post('/skills/creator/package/file/save-content', json=body)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['data']['file']['text'], body['text'])
            self.assertEqual((await client.post('/skills/creator/package/file/save-content', json=body)).status_code, 409)
            response = await client.get('/skills/creator/package/file/detail', params={**query, 'file_key': 'assets/unknown.bin'})
            self.assertEqual(response.json()['data']['editor'], 'download')
            self.assertEqual((await client.get('/skills/creator/package/file/detail', params={**query, 'file_key': '../SKILL.md'})).status_code, 422)
            self.assertEqual((await client.post('/skills/creator/package/file/save-content', json={**body, 'file_key': '../SKILL.md'})).status_code, 422)
            self.assertEqual((await client.post('/skills/creator/package/file/save-content', json={**body, 'unexpected': True})).status_code, 422)
            app.dependency_overrides[DependAuth.dependency] = lambda: self.other
            self.assertEqual((await client.get('/skills/creator/package/file/detail', params=query)).status_code, 404)
            self.assertEqual((await client.post('/skills/creator/package/file/save-content', json=body)).status_code, 404)

    async def test_creator_word_and_spreadsheet_use_shared_editors(self):
        from docx import Document
        from openpyxl import Workbook, load_workbook
        from applications.chat.services import creator_files
        from applications.chat.schemas.creator_schema import CreatorSaveWord, CreatorSaveSheet
        document = Document(); document.add_paragraph('original paragraph')
        doc = io.BytesIO(); document.save(doc)
        book = Workbook(); book.active['A1'] = 'original cell'
        xlsx = io.BytesIO(); book.save(xlsx); book.close()
        data = io.BytesIO(archive())
        with zipfile.ZipFile(data, 'a') as target:
            target.writestr('creator-sample/assets/template.docx', doc.getvalue())
            target.writestr('creator-sample/assets/template.xlsx', xlsx.getvalue())
        row = await creator.register_package(self.task, data.getvalue(), self.user.id, {'mode': 'create'})
        detail = creator_files.preview_file(row, 'assets/template.docx')
        self.assertEqual(detail['editor'], 'word')
        await creator_files.save_file(CreatorSaveWord(package_id=row.id, file_key='assets/template.docx',
            package_hash=detail['package_hash'], base_hash=detail['base_hash'],
            paragraphs=[{'id': detail['blocks'][0]['id'], 'text': 'saved paragraph'}]), self.user)
        await row.refresh_from_db()
        detail = creator_files.preview_file(row, 'assets/template.xlsx')
        self.assertEqual(detail['editor'], 'sheet')
        page = creator_files.preview_sheet(row, 'assets/template.xlsx', detail['package_hash'], detail['base_hash'], 0, 0, 0, 25, 20)
        self.assertEqual(page['rows'][0][0]['value'], 'original cell')
        await creator_files.save_file(CreatorSaveSheet(package_id=row.id, file_key='assets/template.xlsx',
            package_hash=detail['package_hash'], base_hash=detail['base_hash'],
            cells=[{'sheet_index': 0, 'address': 'A1', 'type': 'text', 'value': 'saved cell'}]), self.user)
        await row.refresh_from_db()
        content, files = creator_files.file_content(row, 'assets/template.xlsx')
        book = load_workbook(io.BytesIO(content)); self.assertEqual(book.active['A1'].value, 'saved cell'); book.close()
        self.assertEqual(Document(io.BytesIO(files['assets/template.docx'])).paragraphs[0].text, 'saved paragraph')

    async def write_creator_prompt(self, text, message_id=None):
        from applications.chat.services.history_files import write_history_events
        await write_history_events(self.user.id, self.conversation.id, [{
            'type': 'message_content', 'generation': self.task.generation,
            'message_id': message_id or self.task.user_message_id, 'content': text}])

    async def test_generated_suggestions_resolve_names_and_use_published_class_stage(self):
        raw = ('---\nname: creator-sample\ndescription: Generate cases\nmetadata:\n'
               '  skill_class_name: 示例大类\n  test_stage_name: 测试执行\n---\n# Instructions\n')
        await TestStage.create(id=2, name='测试执行', code='execution')
        row = await creator.register_package(self.task, archive(raw.encode(), False), self.user.id, {'mode': 'create'})
        detail = await creator.package_detail(row)
        self.assertEqual(detail['suggested_context'], {
            'class_id': 1, 'class_name': '示例大类', 'test_stage_id': 1, 'test_stage_name': '测试设计'})
        self.assertFalse(detail['validation']['contract_verified'])

    async def test_default_prompt_user_filled_class_and_stage_are_extracted(self):
        await self.write_creator_prompt('用skill-creator帮我生成一个Skill：把需求变成用例，面向核心应用/测试设计，所属大类为示例大类。')
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        self.assertEqual(row.suggested_context['class_id'], 1)
        self.assertEqual(row.suggested_context['test_stage_name'], '测试设计')
        self.assertEqual((await creator.package_detail(row))['suggested_context'], row.suggested_context)

    async def test_later_user_correction_overrides_initial_form_and_generated_hint(self):
        await self.write_creator_prompt('面向测试设计，所属大类为示例大类。')
        await TestStage.create(id=2, name='测试执行', code='execution')
        await DeveloperSkillClass.create(id=2, name='脚本执行', test_stage_id=2,
            publication_status='PUBLISHED', published_revision=1)
        message = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='user')
        await self.write_creator_prompt('改为测试执行，所属大类为脚本执行。', message.id)
        await ChatTask.filter(id=self.task.id).update(user_message_id=message.id)
        await self.task.refresh_from_db()
        raw = ('---\nname: creator-sample\ndescription: Generate scripts\nmetadata:\n'
               '  skill_class_id: 1\n---\n# Instructions\n')
        row = await creator.register_package(self.task, archive(raw.encode(), False), self.user.id,
            {'mode': 'create', 'suggested_context': {'class_id': 1}})
        self.assertEqual(row.suggested_context['class_id'], 2)
        self.assertEqual(row.suggested_context['test_stage_id'], 2)

    async def test_stage_correction_does_not_keep_an_incompatible_old_class(self):
        await TestStage.create(id=2, name='测试执行', code='execution')
        await self.write_creator_prompt('不要测试设计，改为测试执行。')
        row = await creator.register_package(self.task, archive(), self.user.id,
            {'mode': 'create', 'suggested_context': {'class_id': 1}})
        self.assertEqual(row.suggested_context, {'test_stage_id': 2, 'test_stage_name': '测试执行'})

    async def test_clarification_uses_submitted_answer_not_option_names_in_question(self):
        await TestStage.create(id=2, name='测试执行', code='execution')
        question = await questions.create_question(self.task, self.user.id, 'stage-choice',
            [{'question': '测试设计还是测试执行？', 'options': [{'label': '测试设计'}, {'label': '测试执行'}]}])
        await questions.submit_answer(QuestionAnswer(question_id=question.id,
            answers={'测试设计还是测试执行？': '测试执行'}), self.user)
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        self.assertEqual(row.suggested_context, {'test_stage_id': 2, 'test_stage_name': '测试执行'})

    async def test_older_package_ignores_later_messages_and_other_users(self):
        await self.write_creator_prompt('面向测试设计，所属大类为示例大类。')
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        await TestStage.create(id=2, name='测试执行', code='execution')
        message = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='user')
        await self.write_creator_prompt('改为测试执行。', message.id)
        detail = await creator.package_detail(row)
        self.assertEqual(detail['suggested_context']['class_id'], 1)
        from applications.chat.services.creator_context import package_suggestions
        self.assertEqual(await package_suggestions(self.task, self.other.id, {}, {}), {})

    async def test_unknown_and_unpublished_generated_classes_are_not_prefilled(self):
        await DeveloperSkillClass.create(id=2, name='未发布大类', test_stage_id=1)
        raw = ('---\nname: creator-sample\ndescription: Generate cases\nmetadata:\n'
               '  skill_class_id: 2\n  skill_class_name: 未发布大类\n  test_stage_name: 测试设计\n---\n# Instructions\n')
        row = await creator.register_package(self.task, archive(raw.encode(), False), self.user.id, {'mode': 'create'})
        self.assertEqual(row.suggested_context, {'test_stage_id': 1, 'test_stage_name': '测试设计'})

    async def test_legacy_package_recovers_generated_metadata_without_rewriting_zip(self):
        raw = ('---\nname: creator-sample\ndescription: Generate cases\nmetadata:\n'
               '  skill_class_name: 示例大类\n---\n# Instructions\n')
        data = archive(raw.encode(), False)
        row = await creator.register_package(self.task, data, self.user.id, {'mode': 'create'})
        row.parsed_metadata.pop('suggested_context')
        row.parsed_metadata.pop('context_resolved')
        row.suggested_context = {}
        await row.save(update_fields=['parsed_metadata', 'suggested_context'])
        detail = await creator.package_detail(row)
        self.assertEqual(detail['suggested_context']['class_id'], 1)
        self.assertEqual(read_file(row.storage_key, row.sha256), data)
        await row.refresh_from_db()
        self.assertEqual(row.suggested_context, {})

    async def test_creator_candidates_only_expose_available_published_snapshots(self):
        await DeveloperSkillClass.create(id=2, name='不可见草稿', test_stage_id=1)
        await DeveloperSkillClass.filter(id=1).update(name='编辑中的新名称', publication_status='DRAFT',
            revision=2, published_content={'name': '已发布名称', 'description': '公开说明', 'test_stage_id': 1})
        self.conversation.system_skills = ['skill-creator']
        self.conversation.workflow_context = {'mode': 'create'}
        context = await creator.freeze_context(self.conversation, self.user)
        self.assertEqual([row['name'] for row in context['available_skill_classes']], ['已发布名称'])
        self.assertEqual(context['available_test_stages'][0]['name'], '测试设计')

    async def test_only_creation_and_question_tables_are_required(self):
        import re
        ddl = (Path(__file__).resolve().parents[1] / 'applications/wrq/migrations/skill_creator_tables.sql').read_text(encoding='utf8')
        self.assertEqual(set(re.findall(r'CREATE TABLE IF NOT EXISTS `([^`]+)`', ddl)),
                         {'chat_user_questions', 'skill_creator_packages'})
        rows = await Tortoise.get_connection('default').execute_query_dict(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            "('chat_user_questions','skill_creator_packages','skill_evaluation_reports','skill_optimization_records')")
        self.assertEqual({row['name'] for row in rows}, {'chat_user_questions', 'skill_creator_packages'})

    async def test_stale_question_task_recovery_needs_no_retired_tables(self):
        import socket
        from datetime import datetime, timedelta
        from applications.chat.services import execution
        row = await questions.create_question(self.task, self.user.id, 'stale-worker', [{'question': '输出格式'}])
        await ChatTask.filter(id=self.task.id).update(status='recovering', worker_host=socket.gethostname(),
            heartbeat_at=datetime.now()-timedelta(days=1))
        with patch.object(execution, '_remove_container', new=AsyncMock(return_value=True)):
            await execution.recover_stale_tasks()
        await self.task.refresh_from_db(); await row.refresh_from_db()
        self.assertEqual(self.task.status, 'failed')
        self.assertEqual(row.status, 'cancelled')

    async def test_package_preview_text_binary_and_file_ownership(self):
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import creator_router
        data=io.BytesIO(archive())
        binary=b'\x89PNG\x00\x01'
        with zipfile.ZipFile(data,'a') as target:target.writestr('creator-sample/assets/logo.png',binary)
        row=await creator.register_package(self.task,data.getvalue(),self.user.id,{'mode':'create'})
        app=FastAPI();app.include_router(creator_router,prefix='/skills/creator')
        app.dependency_overrides[DependAuth.dependency]=lambda:self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            args={'package_id':row.id,'file_key':'SKILL.md'}
            response=await client.get('/skills/creator/package/file',params=args)
            self.assertEqual(response.status_code,200)
            self.assertIn('# Instructions',response.json()['data']['text'])
            args['file_key']='assets/logo.png'
            response=await client.get('/skills/creator/package/file',params=args)
            self.assertIsNone(response.json()['data']['text'])
            response=await client.get('/skills/creator/package/file',params={**args,'download':True})
            self.assertEqual(response.content,binary)
            self.assertEqual((await client.get('/skills/creator/package/file',params={**args,'file_key':'../other'})).status_code,404)
            app.dependency_overrides[DependAuth.dependency]=lambda:self.other
            self.assertEqual((await client.get('/skills/creator/package/file',params=args)).status_code,404)

    async def test_stale_epoch_ack_cannot_resume_new_execution(self):
        row=await questions.create_question(self.task,self.user.id,'stale-ack',[{'question':'格式'}])
        await questions.submit_answer(QuestionAnswer(question_id=row.id,response='Excel'),self.user)
        await ChatTask.filter(id=self.task.id).update(execution_epoch=1)
        await questions.acknowledge_answer(self.task.id,'stale-ack')
        await self.task.refresh_from_db();await row.refresh_from_db()
        self.assertEqual(self.task.status,'waiting_input')
        self.assertEqual(row.status,'submitted')

    async def test_question_epoch_change_does_not_accept_answer(self):
        row = await questions.create_question(self.task, self.user.id, 'old-epoch', [{'question':'输出格式'}])
        await ChatTask.filter(id=self.task.id).update(execution_epoch=1)
        with self.assertRaises(HTTPException) as exc:
            await questions.submit_answer(QuestionAnswer(question_id=row.id, response='Excel'), self.user)
        self.assertEqual(exc.exception.status_code, 409)
        await row.refresh_from_db()
        self.assertIsNone(row.answers)

    async def test_question_expiry_does_not_resume_or_store_answer(self):
        from datetime import timedelta
        from tortoise.timezone import now
        row = await questions.create_question(self.task, self.user.id, 'expired-question', [{'question':'输出格式'}])
        await ChatUserQuestion.filter(id=row.id).update(expires_at=now()-timedelta(seconds=1))
        with self.assertRaises(HTTPException) as exc:
            await questions.submit_answer(QuestionAnswer(question_id=row.id, response='Excel'), self.user)
        self.assertEqual(exc.exception.status_code, 410)
        with self.assertRaises(RuntimeError):
            await questions.wait_answer(row.id, SimpleNamespace(stdin=None), None, self.task)
        await row.refresh_from_db()
        self.assertEqual(row.status,'expired'); self.assertIsNone(row.answers)

    async def test_question_rejects_partial_unknown_options_and_changed_retry(self):
        row = await questions.create_question(self.task, self.user.id, 'multi-question', [
            {'question':'输出格式','multiSelect':True,'options':[{'label':'Excel'},{'label':'CSV'}]},
            {'question':'生成规则'}])
        for answers in [{'不属于本轮':'内容'}, {'输出格式':['Excel']}, {'输出格式':['不存在的选项'],'生成规则':'字典'}]:
            with self.assertRaises(HTTPException):
                await questions.submit_answer(QuestionAnswer(question_id=row.id,answers=answers),self.user)
        await row.refresh_from_db(); self.assertIsNone(row.answers)
        await questions.submit_answer(QuestionAnswer(question_id=row.id,answers={'输出格式':['Excel','CSV'],'生成规则':'字典'}),self.user)
        with self.assertRaises(HTTPException) as exc:
            await questions.submit_answer(QuestionAnswer(question_id=row.id,response='更改答案'),self.user)
        self.assertEqual(exc.exception.status_code,409)

    async def test_sql_answer_continues_when_redis_notifications_fail(self):
        row = await questions.create_question(self.task,self.user.id,'redis-outage',[{'question':'格式'}])
        class Stdin:
            payload=None
            def write(self, data): self.payload=json.loads(data)
            async def drain(self): pass
        stdin=Stdin()
        with patch.object(questions,'notification_client',side_effect=ConnectionError('isolated outage')):
            worker=asyncio.create_task(questions.wait_answer(row.id,SimpleNamespace(stdin=stdin),None,self.task))
            try:
                await asyncio.sleep(0.02)
                self.assertFalse(worker.done())
                await questions.submit_answer(QuestionAnswer(question_id=row.id,response='Excel'),self.user)
                await asyncio.wait_for(worker,3)
            finally:
                if not worker.done(): worker.cancel(); await asyncio.gather(worker,return_exceptions=True)
        self.assertEqual(stdin.payload['answers'],{'格式':'Excel'})

    async def test_question_file_upload_is_owned_and_visible_in_original_workspace(self):
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import question_router
        root=Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR)/'chat_work'/'attachment-case'
        (root/'input').mkdir(parents=True)
        await ChatTask.filter(id=self.task.id).update(workspace_key='chat_work/attachment-case')
        row=await questions.create_question(self.task,self.user.id,'attach-question',[{'question':'数据规则'}])
        app=FastAPI();app.include_router(question_router,prefix='/chat/question')
        app.dependency_overrides[DependAuth.dependency]=lambda:self.other
        data={'answer':json.dumps({'question_id':row.id,'response':'见附件'})}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            with patch('applications.chat.services.attachments.upload_root',return_value=self.root/'uploads'):
                denied=await client.post('/chat/question/answer-with-files',data=data,files={'files':('sample.txt',b'rules')})
                self.assertEqual(denied.status_code,404)
                app.dependency_overrides[DependAuth.dependency]=lambda:self.user
                response=await client.post('/chat/question/answer-with-files',data=data,files={'files':('sample.txt',b'rules')})
        self.assertEqual(response.status_code,200,response.text)
        await row.refresh_from_db()
        self.assertEqual(row.status,'submitted')
        self.assertEqual(row.attachment_refs[0]['file_name'],'sample.txt')
        relative=row.attachment_refs[0]['path'].removeprefix('/input/')
        self.assertEqual((root/'input'/relative).read_bytes(),b'rules')
        await self.task.refresh_from_db();self.assertEqual(self.task.status,'waiting_input')

    async def test_duplicate_name_import_is_not_an_update(self):
        _,_,skill=await self.make_skill()
        task=await ChatTask.create(conversation_id=self.conversation.id,generation=1,user_message_id=self.task.user_message_id,status='running')
        package=await creator.register_package(task,archive(),self.user.id,{'mode':'create'})
        with self.assertRaises((HTTPException,DeveloperError)):
            await creator.import_package(CreatorImport(package_id=package.id,name='我的技能',class_id=1,application_paso='app',test_stage_id=1),self.user)
        await skill.refresh_from_db()
        self.assertEqual(skill.current_revision,1);self.assertEqual(await Skill.all().count(),1)

    async def test_update_rejects_debugging_and_multiple_skill_roots(self):
        _,_,skill=await self.make_skill()
        await Skill.filter(id=skill.id).update(display_status='DEBUGGING')
        await skill.refresh_from_db()
        with self.assertRaises(DeveloperError):await self.prepare_update(skill)
        await Skill.filter(id=skill.id).update(display_status='DRAFT')
        await skill.refresh_from_db()
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w') as target:
            target.writestr('one/SKILL.md',b'---\nname: one\ndescription: One\n---\nBody')
            target.writestr('two/SKILL.md',b'---\nname: two\ndescription: Two\n---\nBody')
        with self.assertRaises(DeveloperError):await self.prepare_update(skill,data.getvalue())
        await skill.refresh_from_db();self.assertEqual(skill.current_revision,1)

    async def test_update_rejects_tampered_definition_and_keeps_old_revision(self):
        from applications.wrq.agent.models.agent_model import SkillImportItem
        _,_,skill=await self.make_skill()
        service,candidate,body=await self.prepare_update(skill)
        item=await SkillImportItem.get(batch_id=candidate['update_token'])
        path=service.importer.directory(candidate['update_token'])/item.payload['markdown_storage']
        path.write_text('tampered',encoding='utf8')
        with self.assertRaises(DeveloperError):await service.confirm(body,self.user)
        await skill.refresh_from_db();self.assertEqual(skill.current_revision,1)

    async def test_completed_update_retries_after_temp_cleanup_but_rejects_new_key(self):
        _,_,skill=await self.make_skill()
        service,candidate,body=await self.prepare_update(skill)
        first=await service.confirm(body,self.user)
        await service.importer.discard(candidate['update_token'],self.user)
        self.assertEqual(await service.confirm(body,self.user),first)
        with self.assertRaises(DeveloperError):
            await service.confirm(body.model_copy(update={'client_request_id':'another-client-request-key'}),self.user)
        await skill.refresh_from_db();self.assertEqual(skill.current_revision,2)

    async def test_zip_hash_corruption_is_detected_before_download(self):
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import creator_router
        row,_,_=await self.make_skill()
        stored_path(row.storage_key).write_bytes(b'corrupted zip')
        app=FastAPI();app.include_router(creator_router,prefix='/skills/creator')
        app.dependency_overrides[DependAuth.dependency]=lambda:self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/skills/creator/package/download',params={'package_id':row.id})
        self.assertEqual(response.status_code,409)
        self.assertNotIn('attachment',response.headers.get('content-disposition',''))

    async def test_full_update_http_body_contract_and_target_permissions(self):
        from fastapi import FastAPI
        from applications.wrq.auth import DependAuth
        from applications.wrq.agent.views.skill_import_view import skill_import
        _, _, skill = await self.make_skill()
        app = FastAPI(); app.include_router(skill_import, prefix='/skills')
        app.dependency_overrides[DependAuth.dependency] = lambda: self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            manifest = {'upload_mode':'zip','files':[{'index':0,'path':'update.zip'}]}
            response = await client.post('/skills/developer/import/update-prepare',
                data={'target_skill_id':skill.id,'expected_revision':skill.current_revision,'manifest':json.dumps(manifest)},
                files={'files':('update.zip',archive(), 'application/zip')})
            self.assertEqual(response.status_code,200,response.text)
            candidate = response.json()['data']
            body = {'target_skill_id':skill.id,'expected_revision':skill.current_revision,
                    'update_token':candidate['update_token'],'client_request_id':'http-update-identifier'}
            response = await client.post('/skills/developer/import/update-confirm',json=body)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['data']['revision'],2)
            self.assertEqual((await client.post('/skills/developer/import/update-confirm',json=body)).json(),response.json())
            app.dependency_overrides[DependAuth.dependency] = lambda: self.other
            self.assertEqual((await client.post('/skills/developer/import/update-confirm',json=body)).status_code,404)

    def test_final_class_contract_check_rejects_conflicting_schema(self):
        contract={'input_schema':{'type':'object'},'output_schema':{'type':'array'}}
        with self.assertRaises(HTTPException):
            creator.check_contract({'schema_input.json':b'{"type":"string"}'},contract)
        checked=creator.check_contract({'schema_input.json':b'{"type":"object"}',
            'schema_output.json':b'{"type":"array"}'},contract)
        self.assertTrue(checked['schema_verified'])
        self.assertFalse(checked['contract_verified'])

    async def prepare_update(self, skill, data=None):
        from fastapi import UploadFile
        from applications.wrq.agent.services.skill_update_import import SkillUpdateImportService
        from applications.wrq.agent.schemas.skill_import_schema import ImportManifest, ImportFile
        service = SkillUpdateImportService()
        replacement = b'---\nname: replacement-skill\ndescription: New description\n---\n\n# New instructions\n'
        candidate = await service.prepare([UploadFile(filename='update.zip', file=io.BytesIO(data or archive(replacement, False)))],
            ImportManifest(upload_mode='zip', files=[ImportFile(index=0, path='update.zip')]),
            skill.id, skill.current_revision, self.user)
        from applications.wrq.agent.schemas.skill_import_schema import UpdateImportConfirm
        body = UpdateImportConfirm(update_token=candidate['update_token'], target_skill_id=skill.id,
            expected_revision=skill.current_revision, client_request_id='same-update-request-identifier')
        return service, candidate, body

    async def test_full_update_replaces_resources_keeps_history_and_published_version(self):
        from applications.wrq.agent.models.agent_model import SkillVersion
        _, _, skill = await self.make_skill()
        old_version = skill.current_version_id
        await SkillVersion.filter(id=old_version).update(version='2.1.0')
        await Skill.filter(id=skill.id).update(display_status='ONLINE', published_version_id=old_version)
        await skill.refresh_from_db()
        service, candidate, body = await self.prepare_update(skill)
        self.assertEqual(candidate['target']['name'], '我的技能')
        result = await service.confirm(body, self.user)
        await skill.refresh_from_db()
        self.assertEqual(result['version'], '2.1.0')
        self.assertEqual(skill.display_status, 'DRAFT')
        self.assertEqual(skill.current_revision, 2)
        self.assertEqual(skill.published_version_id, old_version)
        self.assertEqual((await SkillVersion.get(id=skill.current_version_id)).change_source, 'local_import')
        self.assertEqual(await SkillResourceBinding.filter(skill_version_id=old_version).count(), 1)
        self.assertEqual(await SkillResourceBinding.filter(skill_version_id=skill.current_version_id).count(), 0)
        form = await SkillForm.get(skill_version_id=skill.current_version_id)
        self.assertEqual(form.description, 'New description')
        self.assertEqual(form.technical_name, 'replacement-skill')
        self.assertIsNone(form.compatibility)
        self.assertEqual(form.definition_origin, 'import')
        self.assertEqual(await service.confirm(body, self.user), result)
        self.assertEqual(await SkillVersion.filter(skill_id=skill.id).count(), 2)

    async def test_full_update_ownership_target_revision_and_expiry(self):
        from datetime import timedelta
        from tortoise.timezone import now
        from applications.wrq.agent.models.agent_model import SkillImportBatch
        _, _, skill = await self.make_skill()
        service, candidate, body = await self.prepare_update(skill)
        with self.assertRaises(DeveloperError): await service.confirm(body, self.other)
        with self.assertRaises(DeveloperError):
            await service.confirm(body.model_copy(update={'target_skill_id': skill.id + 1}), self.user)
        with self.assertRaises(DeveloperError):
            await service.confirm(body.model_copy(update={'expected_revision': 2}), self.user)
        await SkillImportBatch.filter(id=candidate['update_token']).update(expires_at=now()-timedelta(seconds=1))
        with self.assertRaises(DeveloperError): await service.confirm(body, self.user)
        await skill.refresh_from_db(); self.assertEqual(skill.current_revision, 1)

    async def test_full_update_concurrent_edit_and_generic_import_cannot_bypass_target(self):
        from applications.wrq.agent.schemas.skill_import_schema import ImportConfirm, ImportSelection
        from applications.wrq.agent.models.agent_model import SkillImportItem
        _, _, skill = await self.make_skill()
        service, candidate, body = await self.prepare_update(skill)
        row = await SkillImportItem.get(batch_id=candidate['update_token'])
        result = await service.importer.confirm(ImportConfirm(import_id=candidate['update_token'],
            items=[ImportSelection(**row.selection)]), self.user)
        self.assertEqual(result['items'][0]['status'], 'FAILED')
        await Skill.filter(id=skill.id).update(current_revision=2)
        with self.assertRaises(DeveloperError): await service.confirm(body, self.user)
        await skill.refresh_from_db(); self.assertEqual(skill.current_revision, 2)
        self.assertEqual(await SkillForm.all().count(), 1)

    async def test_full_update_transaction_failure_preserves_content_and_files(self):
        _, _, skill = await self.make_skill()
        old_version = skill.current_version_id
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as target:
            target.writestr('replacement/SKILL.md', RAW.replace(b'Test description', b'Changed description'))
            target.writestr('replacement/references/sample.txt', b'new resource content')
        service, _, body = await self.prepare_update(skill, data.getvalue())
        with patch.object(service.importer.crud, '_write', AsyncMock(side_effect=RuntimeError('simulated storage failure'))):
            with self.assertRaises(DeveloperError): await service.confirm(body, self.user)
        await skill.refresh_from_db()
        self.assertEqual(skill.current_revision, 1)
        self.assertEqual(skill.current_version_id, old_version)
        self.assertEqual(await SkillForm.all().count(), 1)
        bindings = await SkillResourceBinding.filter(skill_version_id=old_version)
        self.assertEqual(len(bindings), 1)
        from applications.wrq.agent.models.agent_model import Source
        self.assertTrue(Path((await Source.get(id=bindings[0].file_id)).storage_key).is_file())
        self.assertEqual(await Source.all().count(), 1)
        self.assertEqual(len(list((service.importer.root / 'sources').iterdir())), 1)

    async def test_zip_download_and_deferred_routes_unavailable(self):
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import creator_router
        row, _, _ = await self.make_skill()
        app = FastAPI(); app.include_router(creator_router, prefix='/skills/creator')
        app.dependency_overrides[DependAuth.dependency] = lambda: self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/skills/creator/package/download', params={'package_id': row.id})
            self.assertEqual(response.content, read_file(row.storage_key, row.sha256))
            self.assertIn('application/zip', response.headers['content-type'])
            self.assertEqual((await client.get('/skills/creator/evaluation/list', params={'skill_id': 1})).status_code, 404)
            self.assertEqual((await client.post('/skills/creator/optimization/start', json={})).status_code, 404)
            self.assertEqual((await client.post('/skills/creator/open', json={'mode':'evaluate','skill_id':1})).status_code, 422)
            app.dependency_overrides[DependAuth.dependency] = lambda: self.other
            self.assertEqual((await client.get('/skills/creator/package/download', params={'package_id':row.id})).status_code, 404)

    async def test_old_evaluation_conversation_cannot_execute(self):
        self.conversation.system_skills = ['skill-creator']
        self.conversation.workflow_context = {'mode':'evaluate','target_skill_id':1}
        await self.conversation.save()
        with self.assertRaises(HTTPException): await creator.freeze_context(self.conversation, self.user)

    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='creator-test-')
        self.root = Path(self.temporary.name)
        self.patches = [patch.object(PROJECT_CONFIG, 'OUTPUT_DATAGRAM_DIR', str(self.root / 'output')),
            patch.object(PROJECT_CONFIG, 'SKILL_IMPORT_TMP_DIR', str(self.root / 'staging')),
            patch.object(PROJECT_CONFIG, 'CHAT_HISTORY_DIR', str(self.root / 'history')),
            patch.object(PROJECT_CONFIG, 'SKILL_BUILD_DIR', str(self.root / 'build')),
            patch('applications.wrq.agent.services.developer_service_v2.application_options', AsyncMock(return_value=[{'id': 'app', 'name': 'Test'}])),
            patch('applications.wrq.agent.services.knowledge_notification_service.sync_mounts', AsyncMock()),
            patch('applications.wrq.agent.services.knowledge_notification_service.lock_mount_knowledge', AsyncMock()),
            patch.object(questions, 'signal_answer', AsyncMock()),
            patch.object(questions, 'notification_client', return_value=AsyncMock(get=AsyncMock(return_value=None)))]
        for item in self.patches:
            item.start()
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models': [
            'applications.user.models.user_model', 'applications.wrq.agent.models.agent_model',
            'applications.chat.models.chat_model', 'applications.chat.models.creator_model']},
            use_tz=False, timezone='Asia/Shanghai')
        await Tortoise.generate_schemas()
        self.user = await User.create(username='creator1', password='unused', alias='Creator', email='creator@example.test')
        self.other = await User.create(username='creator2', password='unused', alias='Other', email='other@example.test')
        await TestStage.create(id=1, name='测试设计', code='design')
        await DeveloperSkillClass.create(id=1, name='示例大类', test_stage_id=1, publication_status='PUBLISHED', published_revision=1)
        await ResourceCategory.create(code='custom', name='自定义资源')
        self.conversation = await ChatConversation.create(user_id=self.user.id)
        await creator.initialize_history(self.conversation)
        message = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='user')
        from applications.chat.services.history_files import write_history_events
        await write_history_events(self.user.id, self.conversation.id, [{'type': 'message_content', 'generation': 1, 'message_id': message.id, 'content': '开始创作'}])
        self.task = await ChatTask.create(conversation_id=self.conversation.id, generation=1, user_message_id=message.id, status='running')

    async def asyncTearDown(self):
        from applications.chat.services.history_files import close_history_workers
        await close_history_workers()
        await Tortoise.close_connections()
        for item in reversed(self.patches):
            item.stop()
        self.temporary.cleanup()

    async def make_skill(self):
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        body = CreatorImport(package_id=row.id, name='我的技能', class_id=1, application_paso='app', test_stage_id=1)
        result = await creator.import_package(body, self.user)
        return row, body, await Skill.get(id=result['skill_id'])



    async def test_create_open_needs_no_initial_management_fields(self):
        result = await creator.open_creator(CreatorOpen(mode='create'), self.user)
        conversation = await ChatConversation.get(id=result['conversation']['id'])
        self.assertEqual(conversation.system_skills, ['skill-creator'])
        self.assertEqual(conversation.workflow_context['suggested_context'], {})
        self.assertIn('填写输入', result['prompt'])
        self.assertEqual(await ChatTask.filter(conversation_id=conversation.id).count(), 0)
        self.assertTrue((self.root / 'history' / str(self.user.id) / f'{conversation.id}.jsonl').is_file())

    async def test_http_routes_enforce_ownership_and_serialize_waiting_task(self):
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import creator_router, question_router
        from applications.chat.views.chat_view import chat_router
        app = FastAPI()
        app.include_router(creator_router, prefix='/skills/creator')
        app.include_router(question_router, prefix='/chat/question')
        app.include_router(chat_router, prefix='/chat')
        app.dependency_overrides[DependAuth.dependency] = lambda: self.user
        question = await questions.create_question(self.task, self.user.id, 'http-q', [{'question': '选择格式'}])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/chat/question/list', params={'task_id': self.task.id})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['data'][0]['id'], question.id)
            response = await client.post('/chat/question/answer', json={'question_id': question.id, 'response': 'Excel'})
            self.assertEqual(response.status_code, 200, response.text)
            response = await client.get('/skills/creator/package/detail', params={'package_id': 'f' * 32})
            self.assertEqual(response.status_code, 404)
            response = await client.post('/skills/creator/open', json={'mode': 'create'})
            self.assertEqual(response.status_code, 200, response.text)
            conversation_id = response.json()['data']['conversation']['id']
            response = await client.get('/chat/message/list', params={'conversation_id': conversation_id})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['data'], [])

    async def test_executor_question_to_real_package_registration(self):
        context = {'mode': 'create', 'creator_version': builtin_info()['version']}
        await self.run_executor(context)
        result = await creator.creator_results(self.task.id)
        self.assertEqual(len(result['packages']), 1)
        self.assertEqual(result['packages'][0]['files'][0]['path'], 'SKILL.md')

    async def test_invalid_generated_package_is_durable_and_remains_unimported(self):
        raw = archive(RAW.replace(b'compatibility: Python 3', b'compatibility: null'))
        await self.run_executor({'mode': 'create'}, raw)
        row = await SkillCreatorPackage.get(source_task_id=self.task.id)
        self.assertEqual(row.status, 'invalid')
        self.assertFalse(row.validation_result['format_valid'])
        self.assertIn('compatibility', row.validation_result['errors'][0])
        self.assertEqual(read_file(row.storage_key, row.sha256), raw)
        self.assertEqual(len((await creator.package_detail(row))['files']), 2)
        with self.assertRaises(HTTPException) as exc:
            await creator.import_package(CreatorImport(package_id=row.id, name='格式错误', class_id=1,
                application_paso='app', test_stage_id=1), self.user)
        self.assertEqual(exc.exception.status_code, 422)
        self.assertEqual(await Skill.all().count(), 0)
        self.assertFalse(any((self.root / 'output/chat_work').iterdir()))

    async def test_failed_container_cleanup_keeps_live_output_until_recovery(self):
        from applications.chat.services import execution
        raw = archive(RAW.replace(b'compatibility: Python 3', b'compatibility: null'))
        await self.run_executor({'mode': 'create'}, raw, expected_status='recovering', cleanup_ok=False, runtime_error=True)
        original = self.root / 'output' / self.task.workspace_key / 'output/skill.zip'
        self.assertEqual(original.read_bytes(), raw)
        directory = self.root / 'output/chat_diagnostics' / str(self.task.id)
        self.assertFalse((directory / 'output').exists())
        with patch.object(execution, '_remove_container', AsyncMock(return_value=True)):
            await execution.recover_stale_tasks()
        await self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'failed')
        self.assertIn('simulated sandbox error', self.task.error)
        self.assertEqual((directory / 'output/skill.zip').read_bytes(), raw)
        self.assertFalse(original.exists())

    async def test_runtime_failure_exposes_package_and_redacted_logs_to_owner(self):
        from applications.chat.models.chat_model import ChatArtifact
        from applications.chat.views.chat_view import task_data
        fallback = {'type': 'model_fallback', 'model': 'backup-model', 'reason': 'HTTP 504, request_id=ccr-req'}
        failure = {'type': 'error', 'message': 'simulated sandbox error ' + 'x' * 350 + ' request_id=direct-req sk-example-key'}
        await self.run_executor({'mode': 'create'}, archive(), expected_status='failed',
                                runtime_events=[fallback, failure])
        self.assertEqual((self.task.model_route, self.task.actual_model, self.task.fallback_count),
                         ('direct', 'backup-model', 1))
        self.assertEqual(self.task.fallback_reason, fallback['reason'])
        for detail in ('阶段=model_execution', '链路=直连', '模型=backup-model', 'request_id=direct-req',
                       'CCR 切换直连原因：HTTP 504, request_id=ccr-req'):
            self.assertIn(detail, self.task.error)
        self.assertNotIn('sk-example-key', self.task.error)
        row = await SkillCreatorPackage.get(source_task_id=self.task.id)
        self.assertIn('simulated sandbox error', row.validation_result['runtime_error'])
        self.assertTrue(await ChatArtifact.filter(task_id=self.task.id, file_name='运行日志.txt').exists())
        from applications.conversation.services.artifact_source import resolve_artifact
        from applications.conversation.exceptions import ConversationBusinessError
        log = await ChatArtifact.get(task_id=self.task.id, file_name='运行日志.txt')
        resolved = await resolve_artifact(self.user.id, str(log.id))
        self.assertIn('diagnostic stderr', resolved.path.read_text(encoding='utf-8'))
        with self.assertRaises(ConversationBusinessError):
            await resolve_artifact(self.other.id, str(log.id))
        result = await task_data(self.task)
        self.assertEqual(result['creator_result']['packages'][0]['id'], row.id)
        self.assertTrue(result['artifacts'])

    async def test_invalid_format_can_be_viewed_and_downloaded_but_never_imported(self):
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import creator_router
        raw = archive(RAW.replace(b'compatibility: Python 3', b'compatibility: null'))
        # A forged success flag from the model cannot override platform validation.
        row = await creator.register_package(self.task, raw, self.user.id,
            {'mode': 'create', 'format_validation': {'format_valid': True}})
        app = FastAPI()
        app.include_router(creator_router, prefix='/skills/creator')
        app.dependency_overrides[DependAuth.dependency] = lambda: self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/skills/creator/package/detail', params={'package_id': row.id})
            self.assertFalse(response.json()['data']['validation']['format_valid'])
            response = await client.get('/skills/creator/package/file', params={'package_id': row.id, 'file_key': 'SKILL.md'})
            self.assertEqual(response.status_code, 200)
            self.assertIn('compatibility: null', response.json()['data']['text'])
            response = await client.get('/skills/creator/package/download', params={'package_id': row.id})
            self.assertEqual(response.content, raw)
            response = await client.post('/skills/creator/package/import', json={
                'package_id': row.id, 'name': '无效技能', 'class_id': 1, 'application_paso': 'app', 'test_stage_id': 1})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(await Skill.all().count(), 0)

    async def test_next_turn_stages_only_own_unimported_previous_package(self):
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        self.conversation.system_skills = ['skill-creator']
        context = await creator.freeze_context(self.conversation, self.user)
        target = self.root / 'next-input'
        target.mkdir()
        creator.stage_creator(context, target)
        self.assertEqual((target / 'previous-skill.zip').read_bytes(), read_file(row.storage_key, row.sha256))
        other_context = await creator.freeze_context(self.conversation, self.other)
        self.assertNotIn('previous_package', other_context)

    async def test_runtime_error_without_zip_still_keeps_partial_files_downloadable(self):
        from applications.chat.services.task_diagnostics import TaskDiagnostics
        from applications.chat.services.creator_failures import publish_failed_outputs
        from applications.chat.models.chat_model import ChatArtifact
        from applications.conversation.services.artifact_source import resolve_artifact
        await ChatTask.filter(id=self.task.id).update(status='failed', task_type='create',
            runtime_context={'mode': 'create'}, error='sandbox exited before packaging')
        await self.task.refresh_from_db()
        diagnostics = TaskDiagnostics(self.task.id)
        directory = diagnostics.root / 'output'
        directory.mkdir()
        (directory / 'partial.md').write_text('existing generated instructions', encoding='utf-8')
        await publish_failed_outputs(self.task, diagnostics)
        self.assertFalse(await SkillCreatorPackage.filter(source_task_id=self.task.id).exists())
        item = await ChatArtifact.get(task_id=self.task.id, file_name='partial.md')
        artifact = await resolve_artifact(self.user.id, str(item.id))
        self.assertEqual(artifact.path.read_text(encoding='utf-8'), 'existing generated instructions')

    async def test_persistence_error_never_deletes_the_only_generated_package(self):
        from applications.chat.services.task_diagnostics import TaskDiagnostics
        raw = archive(RAW.replace(b'compatibility: Python 3', b'compatibility: null'))
        with patch.object(TaskDiagnostics, 'preserve_output', side_effect=OSError('disk unavailable')):
            await self.run_executor({'mode': 'create'}, raw, expected_status='failed', runtime_error=True)
        self.assertEqual((self.root / 'output' / self.task.workspace_key / 'output/skill.zip').read_bytes(), raw)

    async def test_user_stop_is_auditable(self):
        from applications.chat.views.chat_view import stop
        from applications.chat.schemas.chat_schema import TaskInput
        await stop(TaskInput(task_id=self.task.id), self.user)
        log = self.root / 'output/chat_diagnostics' / str(self.task.id) / 'events.jsonl'
        events = [json.loads(line) for line in log.read_text(encoding='utf8').splitlines()]
        self.assertTrue(any(event['event'] == 'stop_requested' and event['user_id'] == self.user.id for event in events))

    async def test_conversation_cleanup_keeps_failure_evidence(self):
        from applications.chat.services.task_diagnostics import TaskDiagnostics
        from applications.chat.services.chat_service import clear_conversation
        from applications.chat.services.cleanup import process_cleanup
        from applications.chat.models.chat_model import ChatCleanup
        diagnostics = TaskDiagnostics(self.task.id)
        diagnostics.append('stderr.log', 'saved failure evidence')
        diagnostics.root.joinpath('output').mkdir()
        diagnostics.root.joinpath('output/skill.zip').write_bytes(b'failed package')
        await clear_conversation(self.conversation.id, self.user.id)
        await ChatTask.filter(id=self.task.id).update(status='cancelled')
        cleanup = await ChatCleanup.get(conversation_id=self.conversation.id, generation=1)
        with patch('applications.chat.services.cleanup.artifact_root', return_value=self.root / 'artifacts'):
            await process_cleanup(cleanup.id)
        self.assertFalse(await ChatTask.filter(id=self.task.id).exists())
        self.assertEqual(diagnostics.root.joinpath('output/skill.zip').read_bytes(), b'failed package')
        self.assertTrue(diagnostics.root.joinpath('stderr.log').exists())

    async def test_user_cancel_keeps_partial_generated_output(self):
        await self.run_executor({'mode': 'create'}, expected_status='cancelled', stop_during_question=True)
        directory = self.root / 'output/chat_diagnostics' / str(self.task.id)
        self.assertEqual((directory / 'output/skill.zip').read_bytes(), b'partial package')
        self.assertIn('stop_requested', (directory / 'events.jsonl').read_text(encoding='utf8'))

    async def run_executor(self, context, package_data=None, expected_status='success', cleanup_ok=True,
                           stop_during_question=False, runtime_error=False, runtime_events=None):
        from applications.chat.services import execution
        context = {'creator_version': builtin_info()['version'], **context}
        assistant = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='assistant')
        from applications.chat.services.history_files import write_history_events
        await write_history_events(self.user.id, self.conversation.id, [{'type': 'message_content', 'generation': 1, 'message_id': assistant.id, 'content': ''}])
        await ChatTask.filter(id=self.task.id).update(status='pending', assistant_message_id=assistant.id, task_type=context['mode'], runtime_context=context)
        class FakeProcess:
            returncode = None
            def __init__(self):
                self.pid = 100
                self.stdout = asyncio.StreamReader()
                self.stderr = asyncio.StreamReader()
                self.stderr.feed_data(b'comparison diagnostic stderr\n')
                self.stderr.feed_eof()
                self.stdin = self
                self.output_dir = None
            def write(self, data):
                answer = json.loads(data)
                if answer.get('type') == 'question_answer':
                    (self.output_dir / 'skill.zip').write_bytes(package_data or archive(RAW + b'\nHandle empty input explicitly.\n'))
                    events = runtime_events or [({'type': 'error', 'message': 'simulated sandbox error'}
                                                 if runtime_error else {'type': 'result', 'text': '技能包已生成'})]
                    for event in [{'type': 'question_ack', 'id': answer['question_id']}, *events]:
                        self.stdout.feed_data(('CHAT_EVENT=' + json.dumps(event, ensure_ascii=False) + '\n').encode())
                    self.stdout.feed_eof()
            async def drain(self): pass
            async def wait(self): self.returncode = 0; return 0
            def kill(self): self.returncode = -1; self.stdout.feed_eof()
        process = FakeProcess()
        async def launch(session, command, environment):
            session.record['id'] = 'mocked'
            output_mount = next(value for value in command if 'dst=/output' in str(value))
            process.output_dir = Path(output_mount.split('src=', 1)[1].split(',dst=', 1)[0])
            if stop_during_question:
                (process.output_dir / 'skill.zip').write_bytes(b'partial package')
            process.stdout.feed_data(('CHAT_EVENT=' + json.dumps({'type': 'question', 'id': 'bridge-question', 'questions': [{'question': '选择输出'}]}) + '\n').encode())
            return process
        request = {'model': 'test', 'skills': [], 'creator': context, 'case_workbook_headers': []}
        with patch.object(execution, 'build_request', AsyncMock(return_value=(request, []))), \
             patch.object(execution, 'health', return_value=[]), \
             patch.object(execution, 'sandbox_model_environment', return_value={
                 'OPENAI_MODEL': 'test', 'OPENAI_BASE_URL': 'http://gateway.test/v1'}), \
             patch.object(execution, '_remove_container', AsyncMock(return_value=cleanup_ok)), \
             patch.object(execution.SandboxSession, 'follow', launch), \
             patch.object(execution.SandboxSession, 'exit_code', return_value=0), \
             patch.object(execution, 'ReplyFiles', return_value=process):
            worker = asyncio.create_task(execution.execute_task(self.task.id))
            try:
                for _ in range(100):
                    row = await ChatUserQuestion.filter(task_id=self.task.id).first()
                    if row: break
                    await asyncio.sleep(0.03)
                self.assertIsNotNone(row)
                if stop_during_question:
                    from applications.chat.views.chat_view import stop
                    from applications.chat.schemas.chat_schema import TaskInput
                    await stop(TaskInput(task_id=self.task.id), self.user)
                else:
                    await questions.submit_answer(QuestionAnswer(question_id=row.id, response='Excel'), self.user)
                await asyncio.wait_for(worker, 5)
            finally:
                if not worker.done(): worker.cancel(); await asyncio.gather(worker, return_exceptions=True)
        await self.task.refresh_from_db()
        self.assertEqual(self.task.status, expected_status, self.task.error)
    async def test_question_waits_for_valid_answer_then_resumes_original_task(self):
        question = await questions.create_question(self.task, self.user.id, 'tool-1', [
            {'question': '选择输出格式', 'options': [{'label': 'XLSX'}, {'label': 'JSON'}], 'multiSelect': False}])
        await self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'waiting_input')
        with self.assertRaises(HTTPException):
            await questions.submit_answer(QuestionAnswer(question_id=question.id), self.user)
        with self.assertRaises(HTTPException) as exc:
            await questions.submit_answer(QuestionAnswer(question_id=question.id, response='XLSX'), self.other)
        self.assertEqual(exc.exception.status_code, 404)
        class Stdin:
            payload = None
            def write(self, value): self.payload = json.loads(value)
            async def drain(self): pass
        process = SimpleNamespace(stdin=Stdin())
        waiting = asyncio.create_task(questions.wait_answer(question.id, process, None, self.task))
        await asyncio.sleep(0.03)
        self.assertFalse(waiting.done())
        body = QuestionAnswer(question_id=question.id, answers={'选择输出格式': 'XLSX'})
        await questions.submit_answer(body, self.user)
        await questions.submit_answer(body, self.user)  # HTTP retry is idempotent.
        await asyncio.wait_for(waiting, 3)
        self.assertEqual(process.stdin.payload['answers'], {'选择输出格式': 'XLSX'})
        await questions.acknowledge_answer(self.task.id, 'tool-1')
        await self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'running')
        self.assertGreater(self.task.waiting_duration_ms, 0)

    async def test_cancelled_question_cannot_resume(self):
        question = await questions.create_question(self.task, self.user.id, 'tool-2', [{'question': '补充信息'}])
        await ChatTask.filter(id=self.task.id).update(status='cancelling')
        with self.assertRaises(HTTPException) as exc:
            await questions.submit_answer(QuestionAnswer(question_id=question.id, response='继续'), self.user)
        self.assertEqual(exc.exception.status_code, 409)

    async def test_import_reuses_full_existing_service_and_is_idempotent(self):
        from applications.wrq.agent.models.agent_model import SkillVersion
        row, body, skill = await self.make_skill()
        self.assertEqual((await SkillVersion.get(id=skill.current_version_id)).change_source, 'skill_creator')
        repeated = await creator.import_package(body, self.user)
        self.assertEqual(repeated['skill_id'], skill.id)
        self.assertEqual(await Skill.all().count(), 1)
        form = await SkillForm.get(skill_version_id=skill.current_version_id)
        self.assertEqual(form.definition_origin, 'import')
        self.assertEqual(form.description, 'Test description')
        self.assertEqual(await SkillResourceBinding.filter(skill_version_id=skill.current_version_id).count(), 1)
        with self.assertRaises(HTTPException):
            await creator.owned_package(row.id, self.other)

    async def test_import_info_records_actual_selection_not_ai_suggestions(self):
        await TestStage.create(id=2, name='测试执行', code='execution')
        await DeveloperSkillClass.create(id=2, name='用户确认的大类', test_stage_id=2,
            publication_status='PUBLISHED', published_revision=1)
        row = await creator.register_package(self.task, archive(), self.user.id,
            {'mode': 'create', 'suggested_context': {'class_id': 1, 'application_paso': 'ai-app'}})
        body = CreatorImport(package_id=row.id, name='用户确认的技能', class_id=2, application_paso='app', test_stage_id=2)
        result = await creator.import_package(body, self.user)
        await row.refresh_from_db()
        expected = {'name': '用户确认的技能', 'application_paso': 'app', 'class_id': 2,
                    'class_name': '用户确认的大类', 'test_stage_id': 2, 'test_stage_name': '测试执行'}
        detail = await creator.package_detail(row)
        self.assertEqual(detail['imported_context'], expected)
        self.assertEqual(detail['imported_version_id'], result['skill_version_id'])
        self.assertEqual(row.parsed_metadata['imported_context'], expected)
        self.assertEqual(detail['suggested_context']['class_id'], 1)
        self.assertEqual(detail['suggested_context']['application_paso'], 'ai-app')
        # Repeat requests cannot change the receipt or its original association.
        await creator.import_package(body.model_copy(update={'name': '重试改名', 'class_id': 1, 'test_stage_id': 1}), self.user)
        await row.refresh_from_db()
        self.assertEqual((await creator.package_detail(row))['imported_context'], expected)

    async def test_import_receipt_survives_later_skill_and_class_changes(self):
        from applications.wrq.agent.models.agent_model import SkillVersion
        row, _, skill = await self.make_skill()
        await row.refresh_from_db()
        actual = (await creator.package_detail(row))['imported_context']
        next_version = await SkillVersion.create(skill_id=skill.id, revision=2, create_user_login_name=self.user.username)
        await SkillForm.create(skill_version_id=next_version.id, name='后续编辑稿', skill_class_id=1,
            application_paso='another-app', description='编辑稿', instructions='编辑稿')
        await Skill.filter(id=skill.id).update(current_version_id=next_version.id, current_revision=2)
        await TestStage.create(id=2, name='新阶段', code='execution')
        await DeveloperSkillClass.filter(id=1).update(published_revision=2, test_stage_id=2, name='后来修改的大类')
        await TestStage.filter(id=1).update(is_enabled=False)
        self.assertEqual((await creator.package_detail(row))['imported_context'], actual)
        self.assertEqual(actual['name'], '我的技能')
        self.assertEqual(actual['application_paso'], 'app')
        self.assertEqual(actual['test_stage_name'], '测试设计')

    async def test_legacy_import_info_uses_original_version_without_writing_snapshot(self):
        row, _, skill = await self.make_skill()
        await row.refresh_from_db()
        row.parsed_metadata = {key: value for key, value in row.parsed_metadata.items() if key != 'imported_context'}
        row.suggested_context = {'name': 'AI建议名', 'application_paso': 'ai-app'}
        await row.save(update_fields=['parsed_metadata', 'suggested_context'])
        detail = await creator.package_detail(row)
        self.assertEqual(detail['imported_context']['name'], '我的技能')
        self.assertEqual(detail['imported_context']['application_paso'], 'app')
        self.assertEqual(detail['imported_context']['class_id'], 1)
        self.assertEqual(detail['imported_context']['test_stage_id'], 1)
        await row.refresh_from_db()
        self.assertNotIn('imported_context', row.parsed_metadata)
        # Do not pretend that a later class publication is the original stage.
        await DeveloperSkillClass.filter(id=1).update(published_revision=2)
        self.assertIsNone((await creator.package_detail(row))['imported_context']['test_stage_id'])
        row.validation_result = {key: value for key, value in row.validation_result.items() if key != 'class_revision'}
        await row.save(update_fields=['validation_result'])
        self.assertIsNone((await creator.package_detail(row))['imported_context']['test_stage_id'])
        await SkillForm.filter(skill_version_id=skill.current_version_id).delete()
        self.assertEqual((await creator.package_detail(row))['imported_context'], {})

    async def test_import_detail_http_returns_actual_receipt_only_to_owner(self):
        from fastapi import FastAPI
        from services import DependAuth
        from applications.chat.views.creator_view import creator_router
        row, _, _ = await self.make_skill()
        app = FastAPI()
        app.include_router(creator_router, prefix='/skills/creator')
        app.dependency_overrides[DependAuth.dependency] = lambda: self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/skills/creator/package/detail', params={'package_id': row.id})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['data']['imported_context']['application_paso'], 'app')
            app.dependency_overrides[DependAuth.dependency] = lambda: self.other
            self.assertEqual((await client.get('/skills/creator/package/detail', params={'package_id': row.id})).status_code, 404)

    async def test_import_rejects_mismatched_stage_and_unpublished_class(self):
        row = await creator.register_package(self.task, archive(), self.user.id, {'mode': 'create'})
        with self.assertRaises(HTTPException) as exc:
            await creator.import_package(CreatorImport(package_id=row.id, name='Wrong', class_id=1, application_paso='app', test_stage_id=2), self.user)
        self.assertEqual(exc.exception.status_code, 422)
        await DeveloperSkillClass.filter(id=1).update(publication_status='DRAFT', published_revision=None)
        with self.assertRaises(DeveloperError):
            await creator.import_package(CreatorImport(package_id=row.id, name='Wrong', class_id=1, application_paso='app', test_stage_id=1), self.user)
        self.assertEqual(await Skill.all().count(), 0)













    def test_package_blocks_zip_traversal_and_duplicate_definition(self):
        for names in [['../SKILL.md'], ['a/SKILL.md', 'b/SKILL.md']]:
            data = io.BytesIO()
            with zipfile.ZipFile(data, 'w') as target:
                for name in names: target.writestr(name, RAW)
            with self.assertRaises((ValueError, DeveloperError)):
                creator.inspect_package(data.getvalue())
