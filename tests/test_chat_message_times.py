"""Message and conversation timestamps in live and historical floating chat responses."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from tortoise import Tortoise, timezone

from configure import PROJECT_CONFIG
from services import DependAuth
from applications.user.models.user_model import User
from applications.chat.models.chat_model import ChatConversation, ChatMessage, ChatTask
from applications.chat.services.creator_service import initialize_history
from applications.chat.services.history_files import write_history_events, close_history_workers
from applications.chat.views.chat_view import chat_router


class ChatMessageTimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='chat-times-')
        self.config = patch.object(PROJECT_CONFIG, 'CHAT_HISTORY_DIR', str(Path(self.temp.name) / 'history'))
        self.config.start()
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models': [
            'applications.user.models.user_model', 'applications.wrq.agent.models.agent_model',
            'applications.chat.models.chat_model', 'applications.chat.models.creator_model',
            'applications.wrq.models.overview_event_model',
        ]}, use_tz=False, timezone='Asia/Shanghai')
        await Tortoise.generate_schemas()
        self.user = await User.create(username='timer', password='unused', alias='Timer', email='timer@example.test')
        self.conversation = await ChatConversation.create(user_id=self.user.id)
        await initialize_history(self.conversation)
        self.request = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='user')
        self.reply = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='assistant')
        self.started = datetime(2026, 12, 8, 10, 0)
        self.finished = datetime(2026, 12, 8, 10, 8)
        await ChatMessage.filter(conversation_id=self.conversation.id).update(created_time=self.started)
        self.task = await ChatTask.create(conversation_id=self.conversation.id, generation=1,
            user_message_id=self.request.id, assistant_message_id=self.reply.id, status='success',
            started_at=self.started, finished_at=self.finished)
        await write_history_events(self.user.id, self.conversation.id, [
            {'type': 'message_content', 'generation': 1, 'message_id': self.request.id, 'content': '需求'},
            {'type': 'message_content', 'generation': 1, 'message_id': self.reply.id, 'content': '完成'},
        ])
        app = FastAPI()
        app.include_router(chat_router, prefix='/chat')
        app.dependency_overrides[DependAuth.dependency] = lambda: self.user
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')

    async def asyncTearDown(self):
        await self.client.aclose()
        await close_history_workers()
        await Tortoise.close_connections()
        self.config.stop()
        self.temp.cleanup()

    def check_finished(self, data):
        self.assertEqual(datetime.fromisoformat(data['finished_at']).replace(tzinfo=None), self.finished)

    async def test_only_new_messages_change_conversation_activity_and_order(self):
        newer = await ChatConversation.create(user_id=self.user.id, title='会话二')
        await initialize_history(newer)
        await ChatConversation.filter(id=self.conversation.id).update(title='会话一', updated_time=self.started)
        await ChatConversation.filter(id=newer.id).update(created_time=self.finished, updated_time=self.finished)

        async def list_rows(**params):
            response = await self.client.get('/chat/conversation/list', params=params)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['data']

        before = await list_rows()
        ordered_ids = [newer.id, self.conversation.id]
        self.assertEqual([row['id'] for row in before], ordered_ids)
        self.assertEqual(before[0]['activity_time'], before[0]['created_time'])
        original = before[1]
        self.assertEqual(datetime.fromisoformat(original['activity_time']).replace(tzinfo=None), self.started)

        for favorite in (True, False):
            response = await self.client.post('/chat/conversation/favorite', json={
                'conversation_id': self.conversation.id, 'favorite': favorite,
            })
            self.assertEqual(response.status_code, 200, response.text)
            saved = response.json()['data']
            self.assertEqual(saved['favorite'], favorite)
            self.assertEqual(saved['created_time'], original['created_time'])
            self.assertEqual(saved['activity_time'], original['activity_time'])
            self.assertEqual(saved['updated_time'], original['updated_time'])
            self.assertEqual([row['id'] for row in await list_rows()], ordered_ids)
            self.assertEqual([row['id'] for row in await list_rows(favorite=True)], [self.conversation.id] if favorite else [])

        response = await self.client.post('/chat/conversation/rename', json={
            'conversation_id': self.conversation.id, 'title': '会话一修改标题',
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['activity_time'], original['activity_time'])
        self.assertEqual([row['id'] for row in await list_rows(search='会话')], ordered_ids)

        latest_time = datetime(2026, 12, 8, 11, 0)
        with patch.object(timezone, 'now', return_value=timezone.make_aware(latest_time)), \
             patch('applications.chat.views.chat_view.model_ids', return_value=('test',)), \
             patch('applications.chat.views.chat_view.manual_model_error', return_value=None), \
             patch('applications.chat.views.chat_view.model_environment', return_value={}), \
             patch('applications.chat.views.chat_view.start_task'):
            sent = await self.client.post('/chat/send', json={
                'conversation_id': self.conversation.id, 'content': '你好', 'model': 'test',
            })
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(datetime.fromisoformat(sent.json()['data']['activity_time']).replace(tzinfo=None), latest_time)
        rows = await list_rows(limit=1)
        self.assertEqual(rows[0]['id'], self.conversation.id)
        self.assertEqual(rows[0]['activity_time'], sent.json()['data']['activity_time'])
        detail = await self.client.get('/chat/conversation/detail', params={'conversation_id': self.conversation.id})
        self.assertEqual(detail.json()['data']['activity_time'], rows[0]['activity_time'])

    async def test_live_history_background_and_stream_use_same_database_end_time(self):
        for status in ('success', 'failed', 'cancelled'):
            await ChatTask.filter(id=self.task.id).update(status=status)
            response = await self.client.get('/chat/task', params={'task_id': self.task.id})
            self.assertEqual(response.status_code, 200, response.text)
            self.check_finished(response.json()['data'])
            self.check_finished((await self.client.get('/chat/tasks')).json()['data'][0])
            messages = (await self.client.get('/chat/message/list', params={'conversation_id': self.conversation.id})).json()['data']
            reply = next(row for row in messages if row['id'] == self.reply.id)
            request = next(row for row in messages if row['id'] == self.request.id)
            self.check_finished(reply)
            self.assertIsNone(request['finished_at'])
            self.assertEqual(datetime.fromisoformat(request['created_time']).replace(tzinfo=None), self.started)
            stream = await self.client.get('/chat/events', params={'task_id': self.task.id})
            data = next(line[6:] for line in stream.text.splitlines() if line.startswith('data: '))
            self.check_finished(json.loads(data))

    async def test_missing_end_time_stays_null_and_is_not_replaced_by_creation_time(self):
        await ChatTask.filter(id=self.task.id).update(finished_at=None)
        data = (await self.client.get('/chat/task', params={'task_id': self.task.id})).json()['data']
        self.assertIsNone(data['finished_at'])
        messages = (await self.client.get('/chat/message/list', params={'conversation_id': self.conversation.id})).json()['data']
        self.assertIsNone(next(row for row in messages if row['id'] == self.reply.id)['finished_at'])

    async def test_running_task_has_no_end_time(self):
        await ChatTask.filter(id=self.task.id).update(status='running', finished_at=None)
        with patch('applications.chat.services.clarification.pending', AsyncMock(return_value=None)):
            data = (await self.client.get('/chat/task', params={'task_id': self.task.id})).json()['data']
        self.assertEqual(data['status'], 'running')
        self.assertIsNone(data['finished_at'])


if __name__ == '__main__':
    unittest.main()
