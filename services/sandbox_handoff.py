"""Docker holds the event stream and exit status until the database commit.

The backend owns the launch record. Neither this record nor the lock is in a
sandbox mount. Losing a log follower must never signal the workload.
"""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import time
import uuid

import portalocker


class HandoffPending(Exception):
    """Docker control connection lost. Release ownership and reconcile later."""


def save_json(path: Path, value, *, mode=0o600):
    temp = path.with_name(f'.{path.name}.{uuid.uuid4().hex}')
    try:
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            json.dump(value, stream, ensure_ascii=False)
        temp.chmod(mode)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def claim(directory: Path):
    """One follower across overlapping ASGI workers. The kernel releases it on exit."""
    with (directory / '.owner.lock').open('a') as lock:
        try:
            portalocker.lock(lock, portalocker.LOCK_EX | portalocker.LOCK_NB)
        except portalocker.exceptions.LockException:
            yield False
        else:
            yield True


async def _cli(*args, env=None):
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, env=env)
    try:
        output, error = await asyncio.wait_for(proc.communicate(), 45)
    except (TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        if isinstance(exc, TimeoutError):
            raise HandoffPending('Docker 命令超时') from exc
        raise
    if proc.returncode:
        detail = error.decode(errors='replace')[:500]
        if args[1] == 'inspect' and ('No such object' in detail or 'No such container' in detail):
            return None
        if args[1] in ('create', 'start') and 'Conflict' not in detail:
            raise RuntimeError(f'沙箱启动失败：{detail}')
        raise HandoffPending(detail)
    return output.decode().strip()


class SandboxSession:
    def __init__(self, workspace, name, docker='docker'):
        self.path = workspace / 'container.json'
        self.name = name
        self.docker = docker
        self.record = json.loads(self.path.read_text()) if self.path.exists() else None

    def prepare(self, **metadata):
        self.record = dict(metadata, key=uuid.uuid4().hex, started=time.time())
        save_json(self.path, self.record)

    @property
    def elapsed(self):
        return max(0, time.time() - self.record['started'])

    async def inspect(self):
        # Never dump Config.Env, which contains API credentials.
        raw = await _cli(self.docker, 'inspect', '--type', 'container', '--format',
                         '{{.Id}} {{index .Config.Labels "keenrobot.session"}} {{json .State}}',
                         self.record.get('id', self.name))
        if raw is None:
            return None
        cid, key, state = raw.split(' ', 2)
        if key != self.record['key'] or self.record.get('id', cid) != cid:
            raise RuntimeError('沙箱归属不匹配，拒绝接管')
        if 'id' not in self.record:
            self.record['id'] = cid
            save_json(self.path, self.record)
        return json.loads(state)

    async def follow(self, command=None, environment=None):
        if command is not None:
            cid = await _cli(*command[:2], '--label', f"keenrobot.session={self.record['key']}",
                             '--log-driver', 'json-file', *command[2:], env={**os.environ, **environment})
            self.record['id'] = cid
            save_json(self.path, self.record)
        state = await self.inspect()
        if state is None:
            raise RuntimeError('原沙箱不存在，无法接管')
        cid = self.record['id']
        if state['Status'] == 'created':
            await _cli(self.docker, 'start', cid)
        self.finished = state['Status'] in ('exited', 'dead')
        # Replay is intentional, including when the container exited during deployment.
        return await asyncio.create_subprocess_exec(
            self.docker, 'logs', '--follow', cid, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=4 * 1024 * 1024)

    async def exit_code(self, follower):
        if await follower.wait():
            raise HandoffPending('沙箱日志连接断开')
        state = await self.inspect()
        if state is None:
            raise RuntimeError('沙箱已被移除')
        if state['Status'] not in ('exited', 'dead'):
            raise HandoffPending('沙箱尚未退出')
        return state['ExitCode']

    async def remove(self):
        if self.record and await self.inspect() is not None:
            await _cli(self.docker, 'rm', '--force', self.record['id'])


async def disconnect(process):
    if process and process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.communicate(), 5)
        except TimeoutError:
            pass


async def watch_sandboxes(*, chat=True):
    from configure import LOGGER
    from applications.zhaoyunlong.services.online_debug_run_service import OnlineDebugRunService
    scans = [OnlineDebugRunService.resume_tasks]
    if chat:
        from applications.chat.services.execution import resume_tasks
        scans.append(resume_tasks)
    while True:
        for scan in scans:
            try:
                await scan()
            except Exception:
                LOGGER.exception('沙箱接管扫描失败: {}', scan.__module__)
        await asyncio.sleep(5)


async def stop_followers(watcher, *, chat=True):
    """Stop only backend monitors, before the DB and Redis connections close."""
    from applications.zhaoyunlong.services.online_debug_run_service import OnlineDebugRunService
    watcher.cancel()
    await asyncio.gather(watcher, return_exceptions=True)
    workers = list(OnlineDebugRunService._tasks.values())
    if chat:
        from applications.chat.services.execution import _workers
        workers.extend(_workers)
    for worker in workers:
        worker.cancel()
    await asyncio.gather(*workers, return_exceptions=True)
