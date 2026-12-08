"""Durable task evidence, independent of task transactions and temporary cleanup."""
import asyncio
import json
import os
from pathlib import Path
import re
import traceback
import uuid
from datetime import datetime

from configure import LOGGER, PROJECT_CONFIG

LOG_LIMIT = 8 * 1024 * 1024
LOG_BACKUPS = 2
PROBE_TIMEOUT_SECONDS = 6


class TaskDiagnostics:
    def __init__(self, task_id):
        self.task_id = int(task_id)
        base = Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve()
        self.root = base / 'chat_diagnostics' / str(self.task_id)
        if self.root.is_symlink() or not self.root.resolve().is_relative_to(base):
            raise ValueError('诊断目录越界')
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.healthy = True
        self.secrets = set()
        self.set_secrets(os.environ)
        self.summary = {'task_id': self.task_id}
        path = self.root / 'summary.json'
        if path.is_file() and not path.is_symlink():
            try:
                self.summary.update(json.loads(path.read_text(encoding='utf8')))
            except (OSError, ValueError):
                pass

    def set_secrets(self, values):
        for key, value in values.items():
            if re.search(r'API_KEY|TOKEN|PASSWORD|SECRET', key, re.I) and isinstance(value, str) and len(value) >= 8:
                self.secrets.add(value)

    def redact(self, text):
        for value in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(value, '[REDACTED]')
        text = re.sub(r'\bsk-[A-Za-z0-9_-]+', '[REDACTED]', text)
        return re.sub(r'(?i)(Bearer\s+)[A-Za-z0-9._~+/-]+', r'\1[REDACTED]', text)

    def append(self, name, text):
        try:
            path = self.root / name
            if path.is_symlink():
                raise ValueError('诊断文件不能为符号链接')
            if path.exists() and path.stat().st_size >= LOG_LIMIT:
                for index in range(LOG_BACKUPS, 0, -1):
                    source = path if index == 1 else path.with_name(f'{name}.{index-1}')
                    target = path.with_name(f'{name}.{index}')
                    if source.exists():
                        os.replace(source, target)
            with path.open('a', encoding='utf8') as stream:
                stream.write(self.redact(text))
            path.chmod(0o600)
            return True
        except (OSError, ValueError):
            self.healthy = False
            LOGGER.error('任务诊断日志写入失败，将保留临时目录: task_id={}', self.task_id)
            return False

    def event(self, kind, **data):
        return self.append('events.jsonl', json.dumps({
            'time': datetime.now().astimezone().isoformat(), 'event': kind, **data,
        }, ensure_ascii=False, default=str) + '\n')

    def update(self, **data):
        path = self.root / 'summary.json'
        if path.is_file() and not path.is_symlink():
            try:
                self.summary.update(json.loads(path.read_text(encoding='utf8')))
            except (OSError, ValueError):
                pass
        self.summary.update(data)
        temporary = self.root / f'.summary-{uuid.uuid4().hex}.tmp'
        try:
            temporary.write_text(self.redact(json.dumps(self.summary, ensure_ascii=False, indent=2, default=str)), encoding='utf8')
            temporary.chmod(0o600)
            os.replace(temporary, self.root / 'summary.json')
        except OSError:
            self.healthy = False
            LOGGER.error('任务诊断摘要写入失败: task_id={}', self.task_id)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                self.healthy = False

    def exception(self, exc, phase):
        self.event('exception', phase=phase, error_type=type(exc).__name__, message=str(exc),
                   traceback=''.join(traceback.format_exception(exc)))
        if not self.summary.get('error'):
            self.update(failure_phase=phase, error_type=type(exc).__name__, error=str(exc),
                        traceback=''.join(traceback.format_exception(exc)))

    def preserve_output(self, workspace):
        workspace = Path(workspace)
        work_root = (Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve() / 'chat_work').resolve()
        if workspace.is_symlink() or not workspace.resolve().is_relative_to(work_root) or workspace.resolve() == work_root:
            raise ValueError('失败现场目录越界')
        source = workspace / 'output'
        if source.is_symlink():
            raise ValueError('失败输出目录不能为符号链接')
        if not source.exists():
            self.event('output_not_present', workspace=workspace.name)
            return
        destination = self.root / 'output'
        if destination.exists() or destination.is_symlink():
            destination = self.root / f'output-{uuid.uuid4().hex}'
        if not destination.resolve().is_relative_to(self.root.resolve()):
            raise ValueError('失败输出留存目录越界')
        # Same data volume: rename only after the container has stopped; never copy a live ZIP.
        source.rename(destination)
        files = []
        for directory, _, names in destination.walk(follow_symlinks=False):
            for name in names:
                path = directory / name
                if len(files) < 1000:
                    files.append({'path': path.relative_to(self.root).as_posix(), 'symlink': path.is_symlink(),
                                  'bytes': path.lstat().st_size})
        self.event('output_preserved', directory=destination.name, files=files,
                   validation='unvalidated', manifest_limit=1000)
        self.update(output_directories=sorted({*self.summary.get('output_directories', []), destination.name}),
                    output_validation='unvalidated')


def record_event(task_id, kind, **data):
    try:
        return TaskDiagnostics(task_id).event(kind, **data)
    except (OSError, ValueError):
        LOGGER.error('无法持久化任务事件: task_id={}, event={}', task_id, kind)
        return False


async def drain_stderr(reader, diagnostics, name='stderr.log'):
    """Drain continuously so stderr backpressure cannot deadlock Docker; bound long lines."""
    pending = b''
    skipping = False
    while chunk := await reader.read(8192):
        pending += chunk
        while b'\n' in pending:
            line, pending = pending.split(b'\n', 1)
            if not skipping:
                diagnostics.append(name, line.decode('utf8', errors='replace') + '\n')
            skipping = False
        if len(pending) > 65536:
            diagnostics.append(name, '[overlong log line omitted]\n')
            pending = b''
            skipping = True
    if pending and not skipping:
        diagnostics.append(name, pending.decode('utf8', errors='replace') + '\n')


async def _read_capped(reader, limit=65536):
    pieces = []
    size = 0
    while chunk := await reader.read(8192):
        if size < limit:
            pieces.append(chunk[:limit-size])
            size += len(pieces[-1])
    return b''.join(pieces)


async def capture_container(name, *, logs=False):
    match = re.fullmatch(r'floating-chat-(\d+)', name)
    if not match:
        return
    try:
        diagnostics = TaskDiagnostics(int(match[1]))
    except (OSError, ValueError):
        LOGGER.error('容器清理前无法创建诊断目录: container={}', name)
        return
    command = ['docker', 'logs', '--tail', '300', name] if logs else ['docker', 'inspect', '--format', '{{json .State}}', name]
    process = None
    readers = []
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
            process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            if logs:
                readers.append(asyncio.create_task(drain_stderr(process.stdout, diagnostics, 'container.log')))
                stdout = None
            else:
                stdout = asyncio.create_task(_read_capped(process.stdout))
                readers.append(stdout)
            readers.append(asyncio.create_task(drain_stderr(process.stderr, diagnostics, 'docker-probe.log')))
            await process.wait()
            await asyncio.gather(*readers)
        if stdout is not None and process.returncode == 0:
            diagnostics.append('container-state.log', stdout.result().decode('utf8', errors='replace') + '\n')
            state = json.loads(stdout.result())
            diagnostics.event('container_state_before_cleanup', state=state)
            diagnostics.update(container_state=state)
        else:
            diagnostics.event('container_probe', logs=logs, returncode=process.returncode)
    except Exception as exc:
        diagnostics.event('container_probe_failed', logs=logs, error_type=type(exc).__name__, message=str(exc))
    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
                await asyncio.wait_for(process.wait(), timeout=2)
            except (ProcessLookupError, TimeoutError):
                pass
        for reader in readers:
            if not reader.done():
                reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
