"""Regressions for integrating UAT clarification timeouts and nested artifacts."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from applications.chat.services import execution


class CreatorArtifactExclusionTests(unittest.TestCase):
    def test_creator_package_is_excluded_before_generic_artifact_size_check(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with (root / 'skill.zip').open('wb') as archive:
                archive.truncate(21 * 1024 * 1024)
            nested = root / 'notes'
            nested.mkdir()
            (nested / 'readme.md').write_text('Real generated notes', encoding='utf8')
            self.assertEqual(execution._collect_artifact_files(root, {'skill.zip'}),
                             [(nested / 'readme.md', None)])
            with self.assertRaises(RuntimeError):
                execution._collect_artifact_files(root)


class ClarificationTimeoutTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 澄清时还会写消息未读状态，隔离该写入，避免依赖其他用例遗留的数据库。
        self.enterContext(patch.object(execution.ChatMessage, 'filter',
                                       return_value=SimpleNamespace(update=AsyncMock())))

    def process(self, event):
        reader = asyncio.StreamReader()
        for value in [event, {'type': 'result', 'text': 'done'}]:
            reader.feed_data(('CHAT_EVENT=' + json.dumps(value) + '\n').encode())
        reader.feed_eof()
        return SimpleNamespace(stdout=reader, returncode=None,
                               stdin=SimpleNamespace(write=Mock(), drain=AsyncMock()))

    async def test_sql_question_wait_is_excluded_from_execution_timeout(self):
        process = self.process({'type': 'question', 'id': 'q1', 'questions': [{'question': 'format?'}]})
        task = SimpleNamespace(id=1, runtime_context=None)
        async with asyncio.timeout(0.05) as deadline:
            async def answer(*args):
                self.assertIsNone(deadline.when())
                await asyncio.sleep(0.08)
            with (patch('applications.chat.services.user_questions.create_question',
                        new=AsyncMock(return_value=SimpleNamespace(id='saved-q1'))),
                  patch('applications.chat.services.user_questions.wait_answer', side_effect=answer)):
                result = await execution._read_events(process, task, 1, set(), 1,
                                                       input_dir=Path('/input'), task_timeout=deadline)
            self.assertIsNotNone(deadline.when())
            self.assertEqual(result, 'done')

    async def test_legacy_redis_question_keeps_timeout_pause_and_answer_protocol(self):
        call_id = 'a' * 32
        process = self.process({'type': 'clarification', 'call_id': call_id,
                                'questions': [{'question': 'format?'}]})
        task = SimpleNamespace(id=1, runtime_context=None)
        async with asyncio.timeout(0.05) as deadline:
            async def answer(*args):
                self.assertIsNone(deadline.when())
                await asyncio.sleep(0.08)
                return {'format?': 'xlsx'}
            with (patch('applications.chat.services.clarification.publish', new=AsyncMock()),
                  patch('applications.chat.services.clarification.read_answer', side_effect=answer),
                  patch('applications.chat.services.clarification.clear', new=AsyncMock()) as clear,
                  patch.object(execution.ChatTask, 'filter', return_value=SimpleNamespace(exists=AsyncMock(return_value=True)))):
                result = await execution._read_events(process, task, 1, set(), 1, task_timeout=deadline)
            clear.assert_awaited_once_with(1)
            self.assertEqual(result, 'done')
            self.assertIsNotNone(deadline.when())
            payload = json.loads(process.stdin.write.call_args.args[0])
            self.assertEqual(payload, {'call_id': call_id, 'answers': {'format?': 'xlsx'}})
