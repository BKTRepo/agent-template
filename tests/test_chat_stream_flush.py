"""Stream flushing regressions: isolated SQLite/history files, no model or Redis."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tests import test_skill_creator_workflow as creator_fixture
from applications.chat.models.chat_model import ChatConversation, ChatMessage, ChatTask
from applications.chat.models.creator_model import ChatUserQuestion
from applications.chat.schemas.creator_schema import QuestionAnswer
from applications.chat.services import clarification, execution, user_questions
from applications.chat.services.chat_service import conversation_data
from applications.chat.services.history_files import history_store, write_history_events


class ChatStreamFlushTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = creator_fixture.CreatorWorkflowTests('test_create_open_needs_no_initial_management_fields')
        await self.fixture.asyncSetUp()
        self.task, self.user, self.conversation = self.fixture.task, self.fixture.user, self.fixture.conversation
        self.assistant = await ChatMessage.create(conversation_id=self.conversation.id, generation=1, role='assistant')
        self.task.assistant_message_id = self.assistant.id
        await self.task.save(update_fields=['assistant_message_id'])
        self.snapshots, self.workers = [], []
        self.saved_event = asyncio.Event()

        async def record(uid, cid, events):
            await write_history_events(uid, cid, events)
            for event in events:
                if event['type'] == 'message_content':
                    self.snapshots.append(event['content'])
                    self.saved_event.set()

        self.patches = [patch.object(execution, 'schedule_history'),
                        patch.object(execution, 'write_history_events', side_effect=record),
                        patch.object(execution, '_REPLY_FLUSH_INTERVAL', 0.05),
                        # Freeze only the executor's clock so a subsequent delta cannot
                        # accidentally satisfy the batch interval before the real idle timer.
                        patch.object(execution, 'time', SimpleNamespace(monotonic=lambda: 1000.0))]
        for item in self.patches:
            item.start()

    async def asyncTearDown(self):
        for worker in self.workers:
            if not worker.done():
                worker.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)
        for item in reversed(self.patches):
            item.stop()
        await self.fixture.asyncTearDown()

    def saved(self):
        return history_store().message_contents(self.user.id, self.conversation.id, 1).get(self.assistant.id, '')

    async def until_saved(self, text):
        async with asyncio.timeout(3):
            while self.saved() != text:
                self.saved_event.clear()
                if self.saved() != text:
                    await self.saved_event.wait()

    def start(self):
        self.reader = asyncio.StreamReader(limit=4 * 1024 * 1024)
        self.read_calls = self.cancelled_reads = 0
        self.answer_sent = asyncio.Event()

        async def readline():
            self.read_calls += 1
            try:
                return await self.reader.readline()
            except asyncio.CancelledError:
                self.cancelled_reads += 1
                raise

        self.process = SimpleNamespace(stdout=SimpleNamespace(readline=readline),
            stdin=SimpleNamespace(write=Mock(side_effect=lambda _: self.answer_sent.set()), drain=AsyncMock()), returncode=None)
        worker = asyncio.create_task(execution._read_events(self.process, self.task, self.assistant.id, [], self.user.id))
        self.workers.append(worker)
        return worker

    def feed(self, *events):
        for event in events:
            self.reader.feed_data(('CHAT_EVENT=' + json.dumps(event, ensure_ascii=False) + '\n').encode())

    async def test_legacy_clarification_flushes_full_prefix_before_wait_and_resumes(self):
        waiting, answer = asyncio.Event(), None
        question_text = '以什么形式交付？'

        async def publish(*_):
            self.assertEqual(self.saved(), '我来先确认交付方式。')

        async def read_answer(_):
            waiting.set()
            return answer

        with patch.object(clarification, 'publish', side_effect=publish), \
             patch.object(clarification, 'read_answer', side_effect=read_answer), \
             patch.object(clarification, 'clear', AsyncMock()) as clear:
            worker = self.start()
            self.feed({'type': 'delta', 'text': '我来'}, {'type': 'delta', 'text': '先确认交付方式。'},
                {'type': 'clarification', 'call_id': 'a' * 32,
                 'questions': [{'question': question_text, 'options': [{'label': 'XLSX'}]}]})
            await asyncio.wait_for(waiting.wait(), 3)
            self.assertFalse(worker.done())
            self.assertEqual((await conversation_data(self.conversation))['unread_count'], 1)
            answer = {question_text: 'XLSX'}
            await asyncio.wait_for(self.answer_sent.wait(), 3)
            self.feed({'type': 'delta', 'text': '明白了。'}, {'type': 'result', 'text': '完成'})
            self.reader.feed_eof()
            self.assertEqual(await asyncio.wait_for(worker, 3), '完成')
            self.assertEqual(self.saved(), '我来先确认交付方式。明白了。')
            self.assertEqual((await conversation_data(self.conversation))['unread_count'], 0)
            self.assertEqual(json.loads(self.process.stdin.write.call_args.args[0])['answers'], answer)
            clear.assert_awaited_once_with(self.task.id)

    async def test_creator_question_flushes_before_waiting_input_and_keeps_answer_ack(self):
        self.task.runtime_context = {'mode': 'create'}
        self.task.task_type = 'create'
        await self.task.save(update_fields=['runtime_context', 'task_type'])
        published = asyncio.Event()
        original = user_questions.create_question
        question = None

        async def create(*args):
            nonlocal question
            self.assertEqual(self.saved(), '用户需要先补充输入材料。')
            question = await original(*args)
            published.set()
            return question

        with patch.object(user_questions, 'create_question', side_effect=create):
            worker = self.start()
            self.feed({'type': 'delta', 'text': '用户'}, {'type': 'delta', 'text': '需要先补充输入材料。'},
                {'type': 'question', 'id': 'creator-question', 'questions': [
                    {'question': '输入材料？', 'options': [{'label': '需求文档'}]}]})
            await asyncio.wait_for(published.wait(), 3)
            self.assertEqual((await ChatTask.get(id=self.task.id)).status, 'waiting_input')
            self.assertEqual((await conversation_data(self.conversation))['unread_count'], 1)
            await user_questions.submit_answer(QuestionAnswer(question_id=question.id, answers={'输入材料？': '需求文档'}), self.user)
            await asyncio.wait_for(self.answer_sent.wait(), 3)
            self.feed({'type': 'question_ack', 'id': 'creator-question'}, {'type': 'delta', 'text': '继续生成。'},
                      {'type': 'result', 'text': '已完成'})
            self.reader.feed_eof()
            self.assertEqual(await asyncio.wait_for(worker, 3), '已完成')
            self.assertEqual(self.saved(), '用户需要先补充输入材料。继续生成。')
            self.assertEqual((await ChatTask.get(id=self.task.id)).status, 'running')
            self.assertEqual((await ChatUserQuestion.get(id=question.id)).status, 'delivered')
            self.assertEqual((await conversation_data(self.conversation))['unread_count'], 0)

    async def test_quiet_stream_flushes_without_another_delta_or_cancelling_read(self):
        worker = self.start()
        self.feed({'type': 'delta', 'text': '我来'})
        await self.until_saved('我来')
        self.feed({'type': 'delta', 'text': '先读取附件。'})
        await self.until_saved('我来先读取附件。')
        self.assertEqual((await conversation_data(self.conversation))['unread_count'], 0)
        self.assertFalse(worker.done())
        self.assertEqual(self.cancelled_reads, 0)
        self.assertEqual(self.read_calls, 3)
        await asyncio.sleep(0.12)
        self.assertEqual(self.snapshots, ['我来', '我来先读取附件。'])
        self.reader.feed_eof()
        self.assertIsNone(await asyncio.wait_for(worker, 3))
        self.assertEqual(self.cancelled_reads, 0)

    async def test_fast_eof_preserves_last_batch_once(self):
        worker = self.start()
        self.feed({'type': 'delta', 'text': '开始'}, {'type': 'delta', 'text': '处理文件。'})
        self.reader.feed_eof()
        await asyncio.wait_for(worker, 3)
        self.assertEqual(self.saved(), '开始处理文件。')
        self.assertEqual(self.snapshots, ['开始', '开始处理文件。'])

    async def test_error_preserves_tail_and_original_error(self):
        worker = self.start()
        self.feed({'type': 'delta', 'text': '开始'}, {'type': 'delta', 'text': '读取附件。'},
                  {'type': 'error', 'message': 'original model error'})
        with self.assertRaisesRegex(RuntimeError, 'original model error'):
            await asyncio.wait_for(worker, 3)
        self.assertEqual(self.saved(), '开始读取附件。')

    async def test_stop_does_not_write_pending_tail(self):
        worker = self.start()
        self.feed({'type': 'delta', 'text': '已显示'})
        await self.until_saved('已显示')
        await ChatTask.filter(id=self.task.id).update(status='cancelling')
        self.feed({'type': 'delta', 'text': '不应在停止后补写'})
        self.reader.feed_eof()
        await asyncio.wait_for(worker, 3)
        self.assertEqual(self.saved(), '已显示')
        self.assertEqual(len(self.snapshots), 1)

    async def test_oversized_delta_does_not_get_persisted_by_error_flush(self):
        worker = self.start()
        self.feed({'type': 'delta', 'text': '开始'}, {'type': 'delta', 'text': '处理附件。'},
                  {'type': 'delta', 'text': 'x' * 500001})
        with self.assertRaisesRegex(RuntimeError, '回复超过长度上限'):
            await asyncio.wait_for(worker, 3)
        self.assertEqual(self.saved(), '开始处理附件。')
        self.assertTrue(all(len(text) <= 500000 for text in self.snapshots))

    async def test_cleared_generation_does_not_restore_old_content(self):
        worker = self.start()
        self.feed({'type': 'delta', 'text': '旧会话'})
        await self.until_saved('旧会话')
        await ChatConversation.filter(id=self.conversation.id).update(generation=2)
        self.feed({'type': 'delta', 'text': '不应写入新会话'})
        self.reader.feed_eof()
        await asyncio.wait_for(worker, 3)
        self.assertEqual(self.saved(), '旧会话')
        self.assertEqual(len(self.snapshots), 1)

    async def test_cancellation_cleans_pending_reader_without_losing_received_tail(self):
        worker = self.start()
        self.feed({'type': 'delta', 'text': '正在处理'})
        await self.until_saved('正在处理')
        self.feed({'type': 'delta', 'text': '附件内容'})
        await self.until_saved('正在处理附件内容')
        worker.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await worker
        self.assertEqual(self.cancelled_reads, 1)


if __name__ == '__main__':
    unittest.main()
