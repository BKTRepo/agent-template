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
from applications.chat.models.chat_model import ChatArtifact, ChatCleanup, ChatConversation, ChatMessage, ChatTask
from applications.chat.services import history_files
from applications.chat.services.cleanup import process_cleanup
from applications.chat.services.creator_service import initialize_history
from applications.chat.services.history_files import write_history_events, close_history_workers, history_store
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

    async def test_scan_preserves_unmatched_files_and_syncs_active_conversations(self):
        orphan = await ChatConversation.create(user_id=self.user.id)
        deleted = await ChatConversation.create(user_id=self.user.id)
        for row in (orphan, deleted):
            await initialize_history(row)
        await orphan.delete()
        await ChatConversation.filter(id=deleted.id).update(state=1)
        paths = [Path(PROJECT_CONFIG.CHAT_HISTORY_DIR) / row.history_path for row in (orphan, deleted)]
        before = [path.read_bytes() for path in paths]
        with patch.object(history_files, 'LOGGER') as log:
            await history_files.resync_histories()
        self.assertEqual([path.read_bytes() for path in paths], before)
        self.assertIn(orphan.id, str(log.warning.call_args_list))
        events = history_store().read(self.user.id, self.conversation.id)
        self.assertEqual([e['data']['content'] for e in events if e['type'] == 'message'], ['需求', '完成'])

    async def test_clear_keeps_new_history_and_only_explicit_delete_removes_it(self):
        cid = self.conversation.id
        response = await self.client.post('/chat/conversation/clear', json={'conversation_id': cid})
        self.assertEqual(response.status_code, 200, response.text)
        cleanup = await ChatCleanup.get(conversation_id=cid, generation=1)
        with patch('applications.chat.services.cleanup.artifact_root', return_value=Path(self.temp.name)):
            await process_cleanup(cleanup.id)
        events = history_store().read(self.user.id, cid)
        self.assertEqual(events[0]['data']['generation'], 2)
        self.assertFalse(any(event['type'] == 'message' for event in events))
        response = await self.client.post('/chat/conversation/delete', json={'conversation_id': cid})
        self.assertEqual(response.status_code, 200, response.text)
        with self.assertRaises(FileNotFoundError):
            history_store().read(self.user.id, cid)

    async def test_cleanup_retries_failed_explicit_file_deletion(self):
        cid = self.conversation.id
        with patch.object(history_files.HistoryFileStore, 'delete', side_effect=PermissionError), \
             patch('applications.chat.services.chat_service.LOGGER'):
            response = await self.client.post('/chat/conversation/delete', json={'conversation_id': cid})
        self.assertEqual(response.status_code, 200, response.text)
        await history_files.resync_histories()
        self.assertIn(cid, history_store().list_ids(self.user.id))
        cleanup = await ChatCleanup.get(conversation_id=cid, generation=1)
        with patch('applications.chat.services.cleanup.artifact_root', return_value=Path(self.temp.name)):
            await process_cleanup(cleanup.id)
        await cleanup.refresh_from_db()
        self.assertEqual(cleanup.status, 'completed')
        self.assertNotIn(cid, history_store().list_ids(self.user.id))

    async def test_delete_all_handles_missing_files_and_preserves_other_users(self):
        other = await User.create(username='other', password='unused', alias='Other', email='other@example.test')
        theirs = await ChatConversation.create(user_id=other.id)
        await initialize_history(theirs)
        await ChatConversation.create(user_id=self.user.id)
        response = await self.client.post('/chat/conversation/delete-all')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['deleted_count'], 2)
        self.assertEqual(history_store().list_ids(self.user.id), [])
        self.assertEqual(history_store().list_ids(other.id), [theirs.id])

    async def test_missing_history_preserves_task_and_artifact_and_recovers_after_restore(self):
        cid = self.conversation.id
        path = Path(PROJECT_CONFIG.CHAT_HISTORY_DIR) / self.conversation.history_path
        original = path.read_bytes()
        path.unlink()
        artifact = await ChatArtifact.create(task_id=self.task.id, file_name='用例.xlsx',
                                             storage_key='private', artifact_type='test_case')
        params = {'conversation_id': cid}
        response = await self.client.get('/chat/message/list', params={**params, 'limit': 1})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body['status'], 'success')
        self.assertTrue(body['history_unavailable'])
        reply, = body['data']
        self.assertEqual((reply['id'], reply['content'], reply['task_id']), (self.reply.id, '', self.task.id))
        self.assertEqual(reply['artifacts'][0]['artifact_id'], str(artifact.id))
        self.assertNotIn('storage_key', reply['artifacts'][0])
        self.check_finished(reply)
        older = await self.client.get('/chat/message/list', params={**params, 'before_id': self.reply.id})
        self.assertEqual([r['id'] for r in older.json()['data']], [self.request.id])
        task = await self.client.get('/chat/task', params={'task_id': self.task.id})
        self.assertEqual(task.json()['data']['content'], '')
        for route, payload in (('/chat/send', {**params, 'content': '你好'}), ('/chat/retry', {'task_id': self.task.id})):
            blocked = await self.client.post(route, json=payload)
            self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertEqual(await ChatMessage.all().count(), 2)
        self.assertFalse(path.exists())
        path.write_bytes(original)
        restored = (await self.client.get('/chat/message/list', params=params)).json()
        self.assertFalse(restored.get('history_unavailable'))
        self.assertEqual([r['content'] for r in restored['data']], ['需求', '完成'])
        self.assertEqual(path.read_bytes(), original)

    async def test_unreadable_history_is_not_rewritten_or_exposed_to_other_users(self):
        path = Path(PROJECT_CONFIG.CHAT_HISTORY_DIR) / self.conversation.history_path
        lines = path.read_text().splitlines()
        metadata = json.loads(lines[0])
        metadata['data']['user_id'] = self.user.id + 1
        misplaced = '\n'.join([json.dumps(metadata), *lines[1:]])
        for content in ('{"type":', '[]', '', lines[0], misplaced):
            path.write_text(content)
            response = await self.client.get('/chat/message/list', params={'conversation_id': self.conversation.id})
            self.assertTrue(response.json()['history_unavailable'])
            self.assertEqual(path.read_text(), content)
        with patch.object(history_files, 'LOGGER'):
            await history_files.resync_histories()
        self.assertEqual(path.read_text(), misplaced)
        other = await User.create(username='other', password='unused', alias='Other', email='other@example.test')
        theirs = await ChatConversation.create(user_id=other.id)
        response = await self.client.get('/chat/message/list', params={'conversation_id': theirs.id})
        self.assertEqual(response.status_code, 404)

    async def test_search_keeps_missing_file_title_and_searches_other_messages(self):
        missing = await ChatConversation.create(user_id=self.user.id, title='需求评审', favorite=True)
        await initialize_history(missing)
        await ChatMessage.create(conversation_id=missing.id, generation=1, role='user')
        await ChatConversation.filter(id=missing.id).update(created_time=self.finished)
        await ChatMessage.filter(conversation_id=missing.id).update(created_time=self.finished)
        store = history_store()
        store.delete(self.user.id, missing.id)

        async def search(term, **params):
            response = await self.client.get('/chat/conversation/list', params={'search': term, **params})
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            return body['total'], [row['id'] for row in body['data']]

        self.assertEqual(await search('完成'), (1, [self.conversation.id]))
        self.assertEqual(await search('评审', favorite=True), (1, [missing.id]))
        self.assertEqual(await search('需求', limit=1), (2, [missing.id]))
        self.assertEqual(await search('需求', offset=1, limit=1), (2, [self.conversation.id]))
        self.assertEqual(await search('不存在的内容'), (0, []))
        with self.assertRaises(FileNotFoundError):
            store.read(self.user.id, missing.id)

    async def test_search_ignores_corrupt_file_and_unindexed_or_previous_messages(self):
        broken = await ChatConversation.create(user_id=self.user.id)
        await initialize_history(broken)
        path = Path(PROJECT_CONFIG.CHAT_HISTORY_DIR) / broken.history_path
        path.write_text('{"type":', encoding='utf-8')
        await write_history_events(self.user.id, self.conversation.id, [
            {'type': 'message_content', 'generation': 1, 'message_id': 999, 'content': '隐藏内容'},
            {'type': 'message_content', 'generation': 0, 'message_id': self.request.id, 'content': '隐藏内容'},
        ])
        for term, expected in [('需求', [self.conversation.id]), ('隐藏内容', [])]:
            response = await self.client.get('/chat/conversation/list', params={'search': term})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([row['id'] for row in response.json()['data']], expected)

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
