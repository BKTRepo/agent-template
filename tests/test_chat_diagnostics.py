"""Durable diagnostics and exact failed-output retention; no external services."""
import asyncio
import json
import os
import socket
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from applications.chat.services import execution
from applications.chat.services import task_diagnostics as diagnostics


class TaskDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        setting = patch.object(diagnostics.PROJECT_CONFIG, 'OUTPUT_DATAGRAM_DIR', str(self.base))
        setting.start()
        self.addCleanup(setting.stop)
        self.record = diagnostics.TaskDiagnostics(81)

    def workspace(self):
        path = self.base / 'chat_work/task-81-test'
        (path / 'output/nested').mkdir(parents=True)
        return path

    def test_preserves_invalid_zip_and_nested_files_byte_for_byte(self):
        workspace = self.workspace()
        raw = b'not even a valid zip'
        (workspace / 'output/skill.zip').write_bytes(raw)
        (workspace / 'output/nested/report.md').write_text('unfinished report', encoding='utf8')
        self.record.preserve_output(workspace)
        self.assertEqual((self.record.root / 'output/skill.zip').read_bytes(), raw)
        self.assertTrue((self.record.root / 'output/nested/report.md').is_file())
        self.assertFalse((workspace / 'output').exists())
        self.assertEqual(self.record.summary['output_validation'], 'unvalidated')

    def test_keeps_existing_evidence_when_another_workspace_is_recovered(self):
        first = self.workspace()
        (first / 'output/skill.zip').write_bytes(b'first')
        self.record.preserve_output(first)
        (first / 'output').mkdir()
        (first / 'output/skill.zip').write_bytes(b'second')
        self.record.preserve_output(first)
        self.assertEqual((self.record.root / 'output/skill.zip').read_bytes(), b'first')
        self.assertEqual(len(self.record.summary['output_directories']), 2)

    def test_failed_move_keeps_the_original_file(self):
        workspace = self.workspace()
        (workspace / 'output/skill.zip').write_bytes(b'original')
        with patch.object(Path, 'rename', side_effect=PermissionError('disk unavailable')):
            with self.assertRaises(PermissionError):
                self.record.preserve_output(workspace)
        self.assertEqual((workspace / 'output/skill.zip').read_bytes(), b'original')

    def test_rejects_workspace_outside_runtime_root(self):
        with self.assertRaises(ValueError):
            self.record.preserve_output(self.base / 'elsewhere')

    def test_redacts_secrets_and_does_not_overwrite_first_failure(self):
        self.record.set_secrets({'ANTHROPIC_API_KEY': 'test-sensitive-key-12345'})
        self.record.exception(ValueError('bad key test-sensitive-key-12345'), 'package_validation')
        self.record.exception(OSError('cleanup failed'), 'cleanup')
        raw = (self.record.root / 'events.jsonl').read_text(encoding='utf8')
        self.assertNotIn('test-sensitive-key-12345', raw)
        self.assertIn('[REDACTED]', raw)
        self.assertIn('cleanup failed', raw)
        self.assertEqual(self.record.summary['failure_phase'], 'package_validation')
        self.assertIn('ValueError', self.record.summary['traceback'])

    def test_summary_merges_container_probe_from_another_instance(self):
        probe = diagnostics.TaskDiagnostics(81)
        probe.update(container_state={'OOMKilled': True, 'ExitCode': 137})
        self.record.update(status='failed')
        saved = json.loads((self.record.root / 'summary.json').read_text(encoding='utf8'))
        self.assertTrue(saved['container_state']['OOMKilled'])

    def test_log_rotation_is_bounded_and_readable(self):
        with patch.object(diagnostics, 'LOG_LIMIT', 20):
            for number in range(10):
                self.record.append('stderr.log', f'entry-{number}................\n')
        files = list(self.record.root.glob('stderr.log*'))
        self.assertEqual(len(files), 3)
        self.assertIn('entry-9', (self.record.root / 'stderr.log').read_text(encoding='utf8'))


class DiagnosticsStreamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        setting = patch.object(diagnostics.PROJECT_CONFIG, 'OUTPUT_DATAGRAM_DIR', temporary.name)
        setting.start()
        self.addCleanup(setting.stop)
        self.record = diagnostics.TaskDiagnostics(82)

    async def test_stderr_retains_error_and_redacts_key_across_chunks(self):
        reader = asyncio.StreamReader()
        self.record.set_secrets({'ANTHROPIC_API_KEY': 'private-credential-12345'})
        worker = asyncio.create_task(diagnostics.drain_stderr(reader, self.record))
        reader.feed_data(b'failed: private-credential-')
        await asyncio.sleep(0)
        reader.feed_data(b'12345; Missing required field: signature\n')
        reader.feed_eof()
        await worker
        text = (self.record.root / 'stderr.log').read_text(encoding='utf8')
        self.assertNotIn('private-credential', text)
        self.assertIn('signature', text)

    async def test_overlong_stderr_does_not_block_following_error(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b'x' * 100000 + b'\nreal error\n')
        reader.feed_eof()
        await diagnostics.drain_stderr(reader, self.record)
        text = (self.record.root / 'stderr.log').read_text(encoding='utf8')
        self.assertIn('overlong log line omitted', text)
        self.assertIn('real error', text)
        self.assertLess(len(text), 1000)

    async def test_sandbox_error_is_not_discarded(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b'CHAT_EVENT={"type":"error","message":"Missing field: signature"}\n')
        reader.feed_eof()
        with self.assertRaisesRegex(RuntimeError, 'signature'):
            await execution._read_events(SimpleNamespace(stdout=reader), None, None, set(), None,
                                         diagnostics=self.record)
        self.assertIn('signature', (self.record.root / 'stdout.log').read_text(encoding='utf8'))

    async def test_capture_keeps_oom_state_without_inspecting_credentials(self):
        stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
        stdout.feed_data(b'{"OOMKilled":true,"ExitCode":137}')
        stdout.feed_eof()
        stderr.feed_eof()
        process = SimpleNamespace(stdout=stdout, stderr=stderr, returncode=0, wait=AsyncMock(return_value=0))
        with patch.object(asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)) as create:
            await diagnostics.capture_container('floating-chat-82')
        args = create.call_args.args
        self.assertEqual(args[:4], ('docker', 'inspect', '--format', '{{json .State}}'))
        saved = json.loads((self.record.root / 'summary.json').read_text(encoding='utf8'))
        self.assertEqual(saved['container_state']['ExitCode'], 137)

    async def test_finished_container_cleanup_does_not_remove_evidence(self):
        self.record.update(status='success', worker_host=socket.gethostname(), container_cleanup_ok=False)
        os.utime(self.record.root / 'summary.json', (0, 0))
        self.record.append('stderr.log', 'retained diagnostic\n')
        with patch.object(execution.ChatTask, 'get_or_none', AsyncMock(return_value=SimpleNamespace(status='success'))), \
             patch.object(execution, '_remove_container', AsyncMock(return_value=True)) as remove:
            await execution.recover_finished_containers()
        remove.assert_awaited_once_with('floating-chat-82')
        self.assertTrue((self.record.root / 'stderr.log').exists())
        saved = json.loads((self.record.root / 'summary.json').read_text(encoding='utf8'))
        self.assertTrue(saved['container_cleanup_ok'])

    async def test_probe_startup_timeout_is_recorded_and_returns(self):
        async def blocked(*args, **kwargs):
            await asyncio.Event().wait()
        with patch.object(asyncio, 'create_subprocess_exec', side_effect=blocked), \
             patch.object(diagnostics, 'PROBE_TIMEOUT_SECONDS', 0.01):
            await asyncio.wait_for(diagnostics.capture_container('floating-chat-82'), timeout=1)
        events = (self.record.root / 'events.jsonl').read_text(encoding='utf8')
        self.assertIn('container_probe_failed', events)
        self.assertIn('TimeoutError', events)

    async def test_container_removal_error_is_retained(self):
        process = SimpleNamespace(returncode=1, communicate=AsyncMock(return_value=(b'', b'permission denied')))
        with patch.object(execution, 'capture_container', AsyncMock()), \
             patch.object(asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)):
            self.assertFalse(await execution._remove_container('floating-chat-82'))
        events = (self.record.root / 'events.jsonl').read_text(encoding='utf8')
        self.assertIn('permission denied', events)
        self.assertIn('container_remove_finished', events)

    async def test_finished_cleanup_never_removes_a_running_task(self):
        self.record.update(worker_host=socket.gethostname(), container_cleanup_ok=False)
        os.utime(self.record.root / 'summary.json', (0, 0))
        with patch.object(execution.ChatTask, 'get_or_none', AsyncMock(return_value=SimpleNamespace(status='running'))), \
             patch.object(execution, '_remove_container', AsyncMock()) as remove:
            await execution.recover_finished_containers()
        remove.assert_not_awaited()

    async def test_failed_output_retention_is_retried_without_touching_a_container(self):
        workspace = self.record.root.parents[1] / 'chat_work/task-82-test/output'
        workspace.mkdir(parents=True)
        (workspace / 'skill.zip').write_bytes(b'invalid but must survive')
        self.record.update(status='failed', worker_host=socket.gethostname(), container_cleanup_ok=True,
                           output_retention_pending=True)
        os.utime(self.record.root / 'summary.json', (0, 0))
        with patch.object(execution.ChatTask, 'get_or_none', AsyncMock(return_value=SimpleNamespace(status='failed'))), \
             patch.object(execution, '_remove_container', AsyncMock()) as remove:
            await execution.recover_finished_containers()
        remove.assert_not_awaited()
        self.assertEqual((self.record.root / 'output/skill.zip').read_bytes(), b'invalid but must survive')


if __name__ == '__main__':
    unittest.main()
