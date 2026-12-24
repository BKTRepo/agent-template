"""Failure reasons come from owned database tasks, in history, polling and SSE."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from tortoise import Tortoise

from configure import PROJECT_CONFIG
from services import DependAuth
from services.generation_errors import public_chat_error, public_debug_error
from applications.user.models.user_model import User
from applications.chat.models.chat_model import ChatConversation, ChatMessage, ChatTask
from applications.chat.services.creator_service import initialize_history
from applications.chat.services.history_files import close_history_workers, write_history_events
from applications.chat.views.chat_view import chat_router


class ChatFailureDetailsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='chat-failures-')
        self.config = patch.object(PROJECT_CONFIG, 'CHAT_HISTORY_DIR', str(Path(self.temp.name) / 'history'))
        self.config.start()
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models': [
            'applications.user.models.user_model', 'applications.wrq.agent.models.agent_model',
            'applications.chat.models.chat_model', 'applications.chat.models.creator_model',
        ]}, use_tz=False, timezone='Asia/Shanghai')
        await Tortoise.generate_schemas()
        self.owner = await User.create(username='failure-owner', password='unused', alias='Owner', email='owner@example.test')
        self.other = await User.create(username='failure-other', password='unused', alias='Other', email='other@example.test')
        self.conversation = await ChatConversation.create(user_id=self.owner.id)
        await initialize_history(self.conversation)
        self.request = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='user')
        self.reply = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='assistant')
        self.hint = '测试用例 Excel 无法读取，请按标准模板核对表头及案例数据。'
        self.reason = '任务ID=42；阶段=validate_artifacts；' + self.hint + '（贷款案例.xlsx）'
        self.task = await ChatTask.create(conversation_id=self.conversation.id, generation=1,
            user_message_id=self.request.id, assistant_message_id=self.reply.id,
            status='failed', error=self.reason, finished_at=datetime(2026, 12, 8, 15, 30))
        await write_history_events(self.owner.id, self.conversation.id, [
            {'type': 'message_content', 'generation': 1, 'message_id': self.request.id, 'content': '生成测试用例'},
            {'type': 'message_content', 'generation': 1, 'message_id': self.reply.id, 'content': 'AI：文件已经生成。'},
        ])
        self.app = FastAPI()
        self.app.include_router(chat_router, prefix='/chat')
        self.app.dependency_overrides[DependAuth.dependency] = lambda: self.owner
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://test')

    async def asyncTearDown(self):
        await self.client.aclose()
        await close_history_workers()
        await Tortoise.close_connections()
        self.config.stop()
        self.temp.cleanup()

    async def history(self):
        response = await self.client.get('/chat/message/list', params={'conversation_id': self.conversation.id})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    async def test_model_completion_text_does_not_hide_persisted_failure(self):
        rows = await self.history()
        reply = next(row for row in rows if row['id'] == self.reply.id)
        request = next(row for row in rows if row['id'] == self.request.id)
        self.assertEqual(reply['content'], 'AI：文件已经生成。')
        self.assertEqual(reply['error'], self.hint)
        self.assertEqual(reply['task_id'], self.task.id)
        self.assertEqual(reply['task_status'], 'failed')
        self.assertIsNone(request['error'])

    async def test_history_polling_background_and_stream_return_the_same_error(self):
        detail = ('任务ID=166；阶段=model_execution；链路=直连；模型=internal-1；沙箱执行失败：'
                  'BadRequestError (HTTP 400, request_id=private)：function.arguments must be valid JSON.'
                  '；CCR 切换直连原因：RateLimitError (HTTP 429)')
        await ChatTask.filter(id=self.task.id).update(error=detail)
        snapshot = (await self.client.get('/chat/task', params={'task_id': self.task.id})).json()['data']
        background = (await self.client.get('/chat/tasks')).json()['data'][0]
        stream = await self.client.get('/chat/events', params={'task_id': self.task.id})
        event = json.loads(next(line[6:] for line in stream.text.splitlines() if line.startswith('data: ')))
        history = next(row for row in await self.history() if row['id'] == self.reply.id)
        for row in (snapshot, background, event, history):
            self.assertEqual(row['error'], '大模型响应失败，请重试。')
            self.assertNotIn('request_id', str(row))
            self.assertEqual(row['task_id'], self.task.id)
        self.assertEqual(background['conversation_id'], self.conversation.id)
        await self.task.refresh_from_db()
        self.assertEqual(self.task.error, detail)

    def test_model_failures_match_debug_hints(self):
        for cause, expected in [('RateLimitError (HTTP 429)', '限额'), ('ReadTimeout', '响应超时'),
                                ('HTTP 400 invalid JSON', '响应失败'), ('HTTP 401', '授权失败'),
                                ('HTTP 503', '暂不可用'), ('context_length_exceeded', '精简内容'),
                                ('模型输出 token 数超限', '拆分任务'), ('流式响应中断', '响应失败')]:
            with self.subTest(cause=cause):
                hint = public_chat_error('任务ID=1；阶段=model_execution；' + cause)
                self.assertIn(expected, hint)
                self.assertEqual(hint, public_debug_error(cause))
        self.assertEqual(public_chat_error('附件已失效，请重新上传'), '附件已失效，请重新上传。')
        self.assertIn('澄清', public_chat_error('等待澄清回答超时，请重新发起任务'))
        self.assertEqual(public_chat_error('模型响应 JSON 无效；重试记录：#1 HTTP 429；#2 ReadTimeout'),
                         '大模型响应失败，请重试。')

    async def test_history_hides_long_unknown_and_missing_causes(self):
        updated = '模型运行失败：' + '具体诊断信息；' * 100
        await ChatTask.filter(id=self.task.id).update(error=updated)
        reply = next(row for row in await self.history() if row['id'] == self.reply.id)
        self.assertEqual(reply['error'], '大模型响应失败，请重试。')
        for detail in (None, 'RuntimeError /private/path'):
            await ChatTask.filter(id=self.task.id).update(error=detail)
            reply = next(row for row in await self.history() if row['id'] == self.reply.id)
            self.assertEqual(reply['error'], '生成失败，请稍后重试。如多次失败，请联系管理员。')

    async def test_nonfailed_history_does_not_present_stale_errors(self):
        await ChatTask.filter(id=self.task.id).update(status='success')
        reply = next(row for row in await self.history() if row['id'] == self.reply.id)
        self.assertIsNone(reply['error'])
        snapshot = (await self.client.get('/chat/task', params={'task_id': self.task.id})).json()['data']
        self.assertIsNone(snapshot['error'])

    async def test_other_users_cannot_read_failure_details(self):
        self.app.dependency_overrides[DependAuth.dependency] = lambda: self.other
        for path, params in (('/chat/task', {'task_id': self.task.id}),
                             ('/chat/message/list', {'conversation_id': self.conversation.id}),
                             ('/chat/events', {'task_id': self.task.id})):
            response = await self.client.get(path, params=params)
            self.assertIn(response.status_code, (403, 404))
        self.assertEqual((await self.client.get('/chat/tasks')).json()['data'], [])
