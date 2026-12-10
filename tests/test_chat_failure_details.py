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
        self.reason = '测试用例 Excel 无法读取，请按标准模板核对表头及案例数据。（贷款案例.xlsx）'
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
        self.assertEqual(reply['error'], self.reason)
        self.assertEqual(reply['task_id'], self.task.id)
        self.assertEqual(reply['task_status'], 'failed')
        self.assertIsNone(request['error'])

    async def test_history_polling_background_and_stream_return_the_same_error(self):
        snapshot = (await self.client.get('/chat/task', params={'task_id': self.task.id})).json()['data']
        background = (await self.client.get('/chat/tasks')).json()['data'][0]
        stream = await self.client.get('/chat/events', params={'task_id': self.task.id})
        event = json.loads(next(line[6:] for line in stream.text.splitlines() if line.startswith('data: ')))
        history = next(row for row in await self.history() if row['id'] == self.reply.id)
        for row in (snapshot, background, event, history):
            self.assertEqual(row['error'], self.reason)
            self.assertEqual(row['task_id'], self.task.id)
        self.assertEqual(background['conversation_id'], self.conversation.id)

    async def test_history_reads_latest_database_reason_and_keeps_long_text(self):
        updated = '模型运行失败：' + '具体诊断信息；' * 100
        await ChatTask.filter(id=self.task.id).update(error=updated)
        reply = next(row for row in await self.history() if row['id'] == self.reply.id)
        self.assertEqual(reply['error'], updated)
        await ChatTask.filter(id=self.task.id).update(error=None)
        reply = next(row for row in await self.history() if row['id'] == self.reply.id)
        self.assertIsNone(reply['error'])

    async def test_nonfailed_history_does_not_present_stale_errors(self):
        await ChatTask.filter(id=self.task.id).update(status='success')
        reply = next(row for row in await self.history() if row['id'] == self.reply.id)
        self.assertIsNone(reply['error'])

    async def test_other_users_cannot_read_failure_details(self):
        self.app.dependency_overrides[DependAuth.dependency] = lambda: self.other
        for path, params in (('/chat/task', {'task_id': self.task.id}),
                             ('/chat/message/list', {'conversation_id': self.conversation.id}),
                             ('/chat/events', {'task_id': self.task.id})):
            response = await self.client.get(path, params=params)
            self.assertIn(response.status_code, (403, 404))
        self.assertEqual((await self.client.get('/chat/tasks')).json()['data'], [])
