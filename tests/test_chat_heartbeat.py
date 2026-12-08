"""Heartbeat fault injection without Docker, Redis, or the configured database."""
import asyncio
from tempfile import TemporaryDirectory
from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tortoise.exceptions import DBConnectionError, OperationalError

from applications.chat.services import execution


class ChatHeartbeatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        setting = patch.object(execution.PROJECT_CONFIG, 'OUTPUT_DATAGRAM_DIR', temporary.name)
        setting.start()
        self.addCleanup(setting.stop)
        self.process = SimpleNamespace(returncode=None, kill=Mock())
        self.query = Mock(exists=AsyncMock(), update=AsyncMock(return_value=1))
        self.patches = [
            patch.object(execution.ChatTask, 'filter', return_value=self.query),
            patch.object(execution, '_remove_container', AsyncMock(return_value=True)),
            patch.object(execution, '_HEARTBEAT_POLL_SECONDS', 0),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    async def test_disconnect_retries_then_heartbeats_and_honors_stop(self):
        self.query.exists.side_effect = [OperationalError('connection lost'), True, False]
        await execution._watch_cancel(self.process, 9, 'floating-chat-9')
        self.assertEqual(self.query.exists.await_count, 3)
        self.query.update.assert_awaited_once()
        execution._remove_container.assert_awaited_once_with('floating-chat-9')
        self.process.kill.assert_called_once()

    async def test_failed_heartbeat_is_retried_without_waiting_another_interval(self):
        self.query.exists.side_effect = [True, True, False]
        self.query.update.side_effect = [DBConnectionError('reconnecting'), 1]
        await execution._watch_cancel(self.process, 9, 'floating-chat-9')
        self.assertEqual(self.query.update.await_count, 2)
        self.process.kill.assert_called_once()

    async def test_hung_query_times_out_then_observes_stop(self):
        cancelled = asyncio.Event()

        async def hung():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        calls = 0

        async def exists():
            nonlocal calls
            calls += 1
            return await hung() if calls == 1 else False

        self.query.exists.side_effect = exists
        with patch.object(execution, '_HEARTBEAT_QUERY_TIMEOUT', 0.01):
            await asyncio.wait_for(execution._watch_cancel(self.process, 9, 'floating-chat-9'), 1)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(calls, 2)
        self.process.kill.assert_called_once()

    async def test_watcher_cancellation_propagates_without_stopping_container(self):
        entered = asyncio.Event()

        async def exists():
            entered.set()
            await asyncio.Event().wait()

        self.query.exists.side_effect = exists
        watcher = asyncio.create_task(execution._watch_cancel(self.process, 9, 'floating-chat-9'))
        await entered.wait()
        watcher.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await watcher
        self.process.kill.assert_not_called()
        execution._remove_container.assert_not_awaited()

    async def test_unexpected_watcher_failure_stops_process_and_is_logged(self):
        self.query.exists.side_effect = ValueError('unexpected bug')
        watcher = asyncio.create_task(execution._watch_cancel(self.process, 9, 'floating-chat-9'))
        with self.assertRaises(ValueError):
            await watcher
        with patch.object(execution, 'LOGGER') as logger:
            execution._watcher_finished(watcher, self.process, 9)
        logger.error.assert_called_once()
        self.process.kill.assert_called_once()


class LocalTaskRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        setting = patch.object(execution.PROJECT_CONFIG, 'OUTPUT_DATAGRAM_DIR', temporary.name)
        setting.start()
        self.addCleanup(setting.stop)

    async def test_local_worker_deduplicates_and_unregisters_on_completion(self):
        gate = asyncio.Event()
        with patch.object(execution, 'execute_task', AsyncMock()) as run:
            async def execute(_):
                await gate.wait()
            run.side_effect = execute
            execution.start_task(987654)
            first = execution._active_workers[987654]
            execution.start_task(987654)
            await asyncio.sleep(0)
            self.assertIs(execution._active_workers[987654], first)
            run.assert_awaited_once_with(987654)
            gate.set()
            await first
            await asyncio.sleep(0)
        self.assertNotIn(987654, execution._active_workers)
        self.assertNotIn(first, execution._workers)

    async def check_recovery(self, status, active, claimed=1):
        row = SimpleNamespace(id=987655, status=status, heartbeat_at=datetime.now()-timedelta(minutes=5))
        query = Mock(limit=AsyncMock(return_value=[row]), update=AsyncMock(return_value=claimed))
        worker = Mock(done=Mock(return_value=not active))
        with patch.dict(execution._active_workers, {row.id: worker}), \
             patch.object(execution.ChatTask, 'filter', return_value=query), \
             patch.object(execution, '_remove_container', AsyncMock(return_value=False)) as remove:
            await execution.recover_stale_tasks()
        return query, remove

    async def test_live_running_and_waiting_workers_are_not_reaped(self):
        for status in ('running', 'waiting_input'):
            query, remove = await self.check_recovery(status, active=True)
            query.update.assert_not_awaited()
            remove.assert_not_awaited()

    async def test_finished_executor_is_recovered(self):
        query, remove = await self.check_recovery('running', active=False)
        query.update.assert_awaited_once_with(status='recovering')
        remove.assert_awaited_once_with('floating-chat-987655')

    async def test_explicit_stop_is_not_protected_by_live_executor(self):
        query, remove = await self.check_recovery('cancelling', active=True)
        query.update.assert_awaited_once_with(status='recovering', error=execution.STOP_REQUESTED)
        remove.assert_awaited_once()

    async def test_changed_heartbeat_prevents_stale_recovery_claim(self):
        query, remove = await self.check_recovery('running', active=False, claimed=0)
        query.update.assert_awaited_once()
        remove.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
