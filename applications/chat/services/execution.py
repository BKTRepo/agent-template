"""悬浮窗容器任务：异步启动、流式保存、取消以及代次校验。"""
import asyncio
from collections import Counter
from contextlib import aclosing
import csv
import io
import json
import os
import re
import shutil
import socket
import stat
import tempfile
import time
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from pathlib import PurePosixPath
from types import SimpleNamespace

from tortoise.transactions import in_transaction
from tortoise.expressions import Q
from tortoise.exceptions import DBConnectionError, OperationalError

from applications.chat.models.chat_model import ChatArtifact, ChatConversation, ChatMessage, ChatSkillCall, ChatTask
from applications.chat.services.artifacts import artifact_path, artifact_root
from applications.chat.services.attachments import (
    retain_task_uploads, stage_attachments, stage_previous_attachments, task_upload_dir,
)
from applications.chat.services.history_files import history_store, schedule_history, sync_history, write_history_events
from applications.chat.services.model_health import ModelReservation, direct_order, health
from applications.conversation.exceptions import ConversationBusinessError
from applications.conversation.services.artifact_workbook import STANDARD_CASE_HEADER, read_workbook
from applications.user.models.user_model import User
from applications.wrq.agent.services.skill_catalog_service import SkillCatalogService
from applications.wrq.agent.services.skill_knowledge_scope import visible_skill_knowledge
from applications.wrq.markdown_storage import read_markdown
from applications.zhaoyunlong.services import debug_retry
from configure import LOGGER, PROJECT_CONFIG
from services.model_gateway import fallback_model_fields, initial_model_fields, sandbox_model_environment
from services.docker_paths import docker_source
from services.sandbox_handoff import HandoffPending, SandboxSession, claim, save_json
from services.sandbox_agents import DEFAULT_MODEL_OUTPUT_TOKENS, safe_error_text
from applications.chat.services.task_diagnostics import TaskDiagnostics, capture_container, drain_stderr, record_event

_workers = set()
_active_workers = {}
_HEARTBEAT_QUERY_TIMEOUT = 10
_HEARTBEAT_POLL_SECONDS = 1
_prefix = 'CHAT_EVENT='
_REPLY_FLUSH_INTERVAL = 0.25
STOP_REQUESTED = '用户请求停止'
SANDBOX_UID = 65534
SANDBOX_GID = 65534
SHARED_ARTIFACT_ROOT = Path('/data/chat-results')


def sandbox_command(name, sandbox, input_dir, output_dir, environment, history_mounts=()):
    # Keep exit/OOM evidence until finally/recovery explicitly removes the container.
    command = ['docker', 'create', '--name', name, '--read-only',
               '--security-opt', 'no-new-privileges:true', '--cap-drop', 'ALL',
               '--pids-limit', '128', '--memory', '1g', '--memory-swap', '1g', '--cpus', '1',
               '--network', os.environ.get('PLATFORM_SANDBOX_NETWORK', 'bridge'),
               '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777',
               '--tmpfs', f'/work:rw,exec,nosuid,nodev,size=256m,uid={SANDBOX_UID},gid={SANDBOX_GID},mode=0700',
               '--mount', f'type=bind,src={docker_source(sandbox)},dst=/skill,readonly',
               '--mount', f'type=bind,src={docker_source(input_dir)},dst=/input,readonly',
               '--mount', f'type=bind,src={docker_source(output_dir)},dst=/output',
               '--workdir', '/work', '--user', f'{SANDBOX_UID}:{SANDBOX_GID}',
               '--env', 'HOME=/tmp', '--env', 'XDG_CACHE_HOME=/tmp/.cache',
               '--env', 'XDG_CONFIG_HOME=/tmp/.config', '--env', 'XDG_DATA_HOME=/tmp/.local/share',
               '--env', 'TMPDIR=/work/tmp', '--env', 'PYTHONUSERBASE=/work/python-user',
               '--env', 'NPM_CONFIG_PREFIX=/work/npm-global', '--env', 'NPM_CONFIG_CACHE=/work/npm-cache',
               '--env', 'PATH=/work/python-user/bin:/work/npm-global/bin:/opt/node/bin:/usr/local/bin:/usr/bin:/bin']
    for key in environment:
        command += ['--env', key]
    for source, destination in history_mounts:
        mount = io.StringIO()
        csv.writer(mount).writerow(('type=bind', f'src={source}', f'dst={destination}', 'readonly'))
        command += ['--mount', mount.getvalue().removesuffix('\r\n')]
    return command + [PROJECT_CONFIG.ZHAOYUNLONG_SANDBOX_IMAGE,
                      'python', '/skill/run.py']


def prepare_sandbox_permissions(input_dir, output_dir):
    # The task's parent directory remains private to the backend; only its scoped mounts enter Docker.
    input_dir.chmod(0o755)
    for path in input_dir.rglob('*'):
        path.chmod(0o755 if path.is_dir() else 0o644)
    output_dir.chmod(0o777)


def start_task(task_id):
    current = _active_workers.get(task_id)
    if current is not None and not current.done():
        return
    worker = asyncio.create_task(execute_task(task_id), name=f'chat-task-{task_id}')
    _workers.add(worker)
    _active_workers[task_id] = worker

    def finished(completed):
        _workers.discard(completed)
        if _active_workers.get(task_id) is completed:
            _active_workers.pop(task_id, None)
        if not completed.cancelled() and completed.exception() is not None:
            try:
                TaskDiagnostics(task_id).exception(completed.exception(), 'worker_exit')
            except (OSError, ValueError):
                pass
            LOGGER.error('悬浮窗执行器异常退出: task_id={}, type={}', task_id, type(completed.exception()).__name__)

    worker.add_done_callback(finished)


def _sandbox_can_read(info):
    if info.st_uid == SANDBOX_UID:
        return bool(info.st_mode & stat.S_IRUSR)
    if info.st_gid == SANDBOX_GID:
        return bool(info.st_mode & stat.S_IRGRP)
    return bool(info.st_mode & stat.S_IROTH)


def _grant_artifact_group_read(source, info):
    """Allow a root-owned archived file to be read by the sandbox's group."""
    if os.geteuid() != 0 or info.st_uid != 0:
        return False
    with source.open('rb') as stream:
        fd = stream.fileno()
        current = os.fstat(fd)
        if (current.st_dev, current.st_ino, current.st_uid) != (info.st_dev, info.st_ino, info.st_uid):
            return False
        mode = stat.S_IMODE(current.st_mode)
        writable_or_executable = stat.S_IWGRP | stat.S_IXGRP
        if mode & writable_or_executable:
            mode &= ~writable_or_executable
            os.fchmod(fd, mode)
        os.fchown(fd, -1, SANDBOX_GID)
        if not mode & stat.S_IRGRP:
            os.fchmod(fd, mode | stat.S_IRGRP)
        return _sandbox_can_read(os.fstat(fd))


async def stage_previous_artifacts(task, input_dir):
    """Prepare read-only mounts for recent artifacts in the same conversation generation."""
    rows = await ChatArtifact.filter(
        task__conversation_id=task.conversation_id, task__generation=task.generation,
        task__status='success', task_id__lt=task.id,
    ).order_by('-task_id', 'id').limit(50)
    if not rows:
        return [], []
    staged, mounts = [], []
    for artifact in rows:
        try:
            source = artifact_path(artifact.storage_key)
            info = source.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 50 * 1024 * 1024:
                continue
            name = Path(artifact.file_name.replace('\\', '/')).name
            if not name or name in ('.', '..'):
                continue
            host_root = os.environ.get('DOCKER_SHARED_HOST_DIR')
            if host_root:
                shared = SHARED_ARTIFACT_ROOT / source.relative_to(artifact_root())
                if not shared.is_file() or not shared.samefile(source):
                    raise ValueError('历史产物与共享挂载目录不一致')
                host_source = docker_source(shared)
            else:
                host_source = source
            if not _sandbox_can_read(info) and not (host_root and _grant_artifact_group_read(source, info)):
                LOGGER.warning('历史产物沙箱不可读: task_id={}, artifact_id={}', task.id, artifact.id)
                continue
            suffix = Path(name).suffix
            if not re.fullmatch(r'\.[a-zA-Z0-9]{1,16}', suffix):
                suffix = ''
            directory = input_dir / 'previous-artifacts' / str(artifact.id)
            directory.mkdir(parents=True, exist_ok=True)
            placeholder = directory / ('file' + suffix)
            placeholder.touch()
            destination = f'/input/previous-artifacts/{artifact.id}/{placeholder.name}'
            mounts.append((host_source, destination))
            staged.append({'artifact_id': artifact.id, 'task_id': artifact.task_id,
                           'file_name': name, 'path': destination})
        except (OSError, ValueError):
            LOGGER.warning('历史产物无法加载: task_id={}, artifact_id={}', task.id, artifact.id)
    return staged, mounts


async def build_request(task, conversation):
    user = await User.get(id=conversation.user_id)
    from applications.chat.services.page_context import request_snapshots
    snapshot_events = await asyncio.to_thread(history_store().read, conversation.user_id, conversation.id)
    snapshot = request_snapshots(snapshot_events, task.generation).get(task.id, {})
    skills, knowledge_ids, packages = [], set(snapshot.get('knowledge_bases', conversation.knowledge_bases) or []), []
    for skill_id in snapshot.get('skills', conversation.skills) or []:
        catalog = SkillCatalogService()
        skill, version, form = await catalog.published(skill_id, online=True)
        instructions = read_markdown(form.skill_markdown_path) if form.skill_markdown_path else form.instructions
        skills.append({'id': skill.id, 'name': form.name, 'description': form.description,
                       'instructions': instructions, 'resource_dir': f'/input/skills/{skill.id}'})
        if version.build_id:
            package_service, built, published_version = await catalog.package(skill.id, version.build_id, online=True)
            archive = package_service._published_archive(built, published_version.version)[0]
            packages.append((skill.id, built, archive))
        knowledge_ids.update(row['id'] for row in await visible_skill_knowledge(version.id, user))
    knowledge = ''
    contents = await asyncio.to_thread(history_store().message_contents, conversation.user_id, conversation.id, task.generation)
    question = contents.get(task.user_message_id)
    if question is None:
        raise RuntimeError('用户消息正文不存在，请检查会话文件')
    if task.runtime_context:
        knowledge_ids.update(task.runtime_context.get('target', {}).get('knowledge_ids', []))
    if knowledge_ids:
        from applications.chat.services.retrieval import retrieve
        chunks = await retrieve(user, sorted(knowledge_ids), question)
        knowledge = '\n\n'.join(str(row.get('content', ''))[:3000] for row in chunks)[:24000]
    if await sync_history(conversation.user_id, conversation.id):
        events = await asyncio.to_thread(history_store().read, conversation.user_id, conversation.id)
        rows = [SimpleNamespace(**entry['data']) for entry in events if entry.get('type') == 'message'
                and entry['data']['id'] <= task.user_message_id
                and (not conversation.summary_message_id or entry['data']['id'] > conversation.summary_message_id)]
        rows.reverse()
    else:
        raise RuntimeError('会话文件不存在，无法加载上下文')
    messages, older, remaining = [], [], 40000
    for row in rows:
        if not row.content and row.role != 'user':
            continue
        content = row.content or '[用户上传了附件]'
        if older or len(content) > remaining:
            if row.id == task.user_message_id:
                raise ValueError('本次输入过长，请缩短后重试')
            older.append({'id': row.id, 'role': row.role, 'content': content})
            continue
        messages.append({'id': row.id, 'role': row.role, 'content': content})
        remaining -= len(content)
    metadata = next((entry['data'] for entry in events if entry.get('type') == 'created'), {})
    return {'auto_model': snapshot.get('auto_model') is True,
            'page_context': snapshot.get('context'), 'model': task.model, 'skills': skills, 'knowledge': knowledge, 'messages': list(reversed(messages)),
            'summary': metadata.get('summary') or '', 'older_messages': list(reversed(older)),
            'creator': task.runtime_context, 'case_workbook_headers': STANDARD_CASE_HEADER}, packages


def stage_skill_packages(packages, input_dir):
    total = 0
    for skill_id, built, contents in packages:
        destination = input_dir / 'skills' / str(skill_id)
        with zipfile.ZipFile(io.BytesIO(contents)) as archive:
            for item in built.get('files', []):
                relative = item.get('path', '')
                if item.get('document_id') is not None or relative in ('SKILL.md', 'manifest.json'):
                    continue
                path = PurePosixPath(relative)
                if not relative or path.is_absolute() or '..' in path.parts or '\\' in relative:
                    raise ValueError('技能资源路径无效')
                info = archive.getinfo(f"{built['name']}/{relative}")
                total += info.file_size
                if total > 50 * 1024 * 1024:
                    raise ValueError('技能资源超过 50MB')
                target = destination.joinpath(*path.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, target.open('wb') as dst:
                    shutil.copyfileobj(src, dst)


async def _event_lines(reader, flush_response, next_flush):
    """Flush a quiet stream's trailing text without cancelling its pending read."""
    pending = None
    try:
        while True:
            deadline = next_flush()
            if deadline is not None and deadline <= time.monotonic():
                await flush_response()
                continue
            if pending is None:
                pending = asyncio.create_task(reader.readline())
            if deadline is None:
                line = await pending
            else:
                done, _ = await asyncio.wait({pending}, timeout=max(0, deadline - time.monotonic()))
                if not done:
                    await flush_response()
                    continue
                line = pending.result()
            pending = None
            if not line:
                return
            yield line
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


def _record_retry(retries, reason, diagnostics):
    number = retries.used + 1
    reason = safe_error_text(reason, limit=300, secrets=diagnostics.secrets if diagnostics else ())
    retries.record(number, reason)
    delay = debug_retry.RETRY_DELAYS[number - 1]
    if diagnostics:
        diagnostics.update(retry_count=number)
        diagnostics.event('model_retry', number=number, delay=delay, reason=reason)
    return delay


async def _reply_to_reselection(process, task, event, refresh_routes, diagnostics):
    number, call_id = event['number'], event['call_id']
    failed = {tuple(pair) for pair in event['failed'] if isinstance(pair, list)
              and len(pair) == 2 and pair[0] in ('direct', 'ccr') and isinstance(pair[1], str)}
    if not await ChatTask.filter(id=task.id, status='running').exists():
        raise RuntimeError('任务已停止')
    try:
        async with asyncio.timeout(10):
            selected = await refresh_routes(failed)
        plan = debug_retry.route_plan(selected) if selected else {'unavailable': True}
    except Exception as exc:
        if diagnostics:
            diagnostics.event('model_reselect_error', number=number, error_type=type(exc).__name__)
        plan = {}
    if not await ChatTask.filter(id=task.id, status='running').exists():
        raise RuntimeError('任务已停止')
    if diagnostics:
        diagnostics.event('model_reselect', number=number, plan=plan)
    process.stdin.write((json.dumps({'call_id': call_id, 'plan': plan}) + '\n').encode())
    await process.stdin.drain()


class ReplyFiles:
    """Publish replies atomically under the read-only input mount, keyed by tool call."""
    def __init__(self, directory):
        self.directory = directory

    def write(self, data):
        value = json.loads(data)
        key = value.get('question_id') or value['call_id']
        if not re.fullmatch(r'[a-f0-9]{32}', key):
            raise RuntimeError('沙箱交互标识无效')
        path = self.directory / f'reply-{key}.json'
        if not path.exists():
            save_json(path, value, mode=0o644)

    async def drain(self):
        pass


async def _read_events(process, task, assistant_id, skill_ids, user_id, input_dir=None, task_timeout=None,
                       diagnostics=None, retries=None, refresh_routes=None):
    retries = retries or debug_retry.DebugRetries()
    last_selection = retries.used
    result, response, flushed_response, last_flush = None, '', '', 0.0
    fallback_count = 0
    cursor = input_dir.parent / 'events.json' if input_dir and getattr(process.stdin, "directory", None) == input_dir else None
    replay_until = json.loads(cursor.read_text())['line'] if cursor and cursor.exists() else 0
    position = checkpoint = 0
    assistant_message = ChatMessage.filter(id=assistant_id)

    async def flush_response():
        nonlocal flushed_response, last_flush
        if position <= replay_until or response == flushed_response:
            return
        snapshot = response
        written = False
        async with in_transaction() as conn:
            current = await ChatConversation.filter(id=task.conversation_id).using_db(conn).select_for_update().first()
            active = await ChatTask.filter(id=task.id, status__in=['running', 'waiting_input']).using_db(conn).select_for_update().first()
            if current and not current.state and current.generation == task.generation and active:
                await write_history_events(user_id, task.conversation_id, [
                    {'type': 'message_content', 'generation': task.generation, 'message_id': assistant_id, 'content': snapshot}])
                written = True
        if written:
            schedule_history(user_id, task.conversation_id)
        # Discard dirty state after stop/clear as well, avoiding a zero-delay retry loop.
        if cursor and written:
            save_json(cursor, {'line': checkpoint})
        flushed_response = snapshot
        last_flush = time.monotonic()

    def next_flush():
        return last_flush + _REPLY_FLUSH_INTERVAL if position > replay_until and response != flushed_response else None

    try:
        async with aclosing(_event_lines(process.stdout, flush_response, next_flush)) as lines:
            async for line in lines:
                if position == replay_until:
                    flushed_response = response
                checkpoint = position
                position += 1
                replay = position <= replay_until
                raw = line.decode('utf-8', errors='replace').strip()
                if diagnostics and not replay:
                    diagnostics.append('stdout.log', raw + '\n')
                if not raw.startswith(_prefix):
                    continue
                try:
                    event = json.loads(raw[len(_prefix):])
                except (ValueError, TypeError):
                    continue
                kind = event.get('type')
                # Reconstruct in-memory text/metrics from the log without replaying writes.
                if replay and kind not in ('delta', 'model_retry', 'model_fallback', 'execution_trace',
                                            'creator_validation', 'result'):
                    continue
                if kind in ('skill_call', 'question', 'model_reselect', 'clarification') and cursor:
                    key = event.get('call_id') or event.get('id')
                    if isinstance(key, str) and re.fullmatch('[a-f0-9]{32}', key) and (
                            input_dir / f'reply-{key}.json').is_file():
                        continue
                if event.get('type') == 'error':
                    message = str(event.get('message') or '沙箱未提供错误详情')
                    if diagnostics:
                        diagnostics.event('sandbox_error', message=message)
                        message = diagnostics.redact(message)
                    raise RuntimeError('沙箱执行失败：' + message[:2000])
                if event.get('type') == 'delta':
                    text = event.get('text')
                    if isinstance(text, str):
                        if len(response) + len(text) > 500000:
                            raise RuntimeError('回复超过长度上限')
                        response += text
                        checkpoint = position
                        if not flushed_response or time.monotonic() - last_flush >= _REPLY_FLUSH_INTERVAL:
                            await flush_response()
                elif event.get('type') == 'skill_call' and event.get('skill_id') in skill_ids:
                    call_id = event.get('call_id')
                    if isinstance(call_id, str) and len(call_id) <= 64:
                        await flush_response()
                        owner = await User.get(id=user_id)
                        _, _, invoked = await SkillCatalogService().published(event['skill_id'], online=True)
                        record, _ = await ChatSkillCall.get_or_create(call_id=call_id, defaults={'task_id': task.id, 'skill_id': event['skill_id'], 'operator_login_name': owner.username, 'skill_name_snapshot': invoked.name})
                        if record.task_id != task.id or record.skill_id != event['skill_id']:
                            raise RuntimeError('技能调用标识冲突')
                        process.stdin.write((json.dumps({'call_id': call_id}) + '\n').encode())
                        await process.stdin.drain()
                elif event.get('type') == 'clarification':
                    from applications.chat.services import clarification
                    call_id = event.get('call_id')
                    if not isinstance(call_id, str) or len(call_id) != 32:
                        raise RuntimeError('澄清请求标识无效')
                    await flush_response()
                    await clarification.publish(task.id, call_id, event.get('questions'))
                    loop = asyncio.get_running_loop()
                    remaining = max(0, task_timeout.when() - loop.time()) if task_timeout and task_timeout.when() else None
                    if task_timeout:
                        task_timeout.reschedule(None)
                    try:
                        await assistant_message.update(unread=True)
                        async with asyncio.timeout(clarification.WAIT_SECONDS):
                            while True:
                                if process.returncode is not None or not await ChatTask.filter(id=task.id, status='running').exists():
                                    raise RuntimeError('任务已停止')
                                answers = await clarification.read_answer(task.id)
                                if answers is not None:
                                    break
                                await asyncio.sleep(0.5)
                        process.stdin.write((json.dumps({'call_id': call_id, 'answers': answers}, ensure_ascii=False) + '\n').encode())
                        await process.stdin.drain()
                    except TimeoutError:
                        raise RuntimeError('等待澄清回答超时，请重新发起任务') from None
                    finally:
                        try:
                            await clarification.clear(task.id)
                        finally:
                            if task_timeout and remaining is not None:
                                task_timeout.reschedule(loop.time() + remaining)
                            await assistant_message.update(unread=False)
                elif event.get('type') == 'question':
                    from .user_questions import create_question, wait_answer
                    if not isinstance(event.get('id'), str) or len(event['id']) > 128:
                        raise RuntimeError('澄清问题标识无效')
                    await flush_response()
                    question = await create_question(task, user_id, event['id'], event.get('questions'))
                    loop = asyncio.get_running_loop()
                    remaining = max(0, task_timeout.when() - loop.time()) if task_timeout and task_timeout.when() else None
                    if task_timeout:
                        task_timeout.reschedule(None)
                    try:
                        await wait_answer(question.id, process, input_dir, task)
                    finally:
                        if task_timeout and remaining is not None:
                            task_timeout.reschedule(loop.time() + remaining)
                        await assistant_message.update(unread=False)
                elif event.get('type') == 'question_ack':
                    from .user_questions import acknowledge_answer
                    await acknowledge_answer(task.id, event.get('id'))
                elif event.get('type') == 'session' and isinstance(event.get('id'), str):
                    await ChatTask.filter(id=task.id).update(sdk_session_id=event['id'][:128])
                elif event.get('type') == 'model_retry':
                    number = event.get('number')
                    if type(number) is not int or number != retries.used + 1 or retries.exhausted:
                        continue
                    delay = _record_retry(retries, str(event.get('reason', '')), None if replay else diagnostics)
                    if task_timeout and task_timeout.when() is not None:
                        task_timeout.reschedule(task_timeout.when() + delay)
                    # 保留前面已完成的工具轮。新正文从失败请求开始的位置继续展示。
                    rollback = event.get('rollback')
                    if type(rollback) is int and 0 < rollback <= len(response):
                        response = response[:-rollback]
                        checkpoint = position
                        await flush_response()
                elif event.get('type') == 'model_reselect':
                    number, call_id = event.get('number'), event.get('call_id')
                    if (not refresh_routes or type(number) is not int or not last_selection < number == retries.used
                            or not isinstance(call_id, str) or not re.fullmatch('[0-9a-f]{32}', call_id)
                            or not isinstance(event.get('failed'), list)):
                        continue
                    last_selection = number
                    await _reply_to_reselection(process, task, event, refresh_routes, diagnostics)
                elif event.get('type') == 'model_fallback':
                    event.setdefault('route', 'direct')  # 兼容旧版仅支持切换到直连的事件
                    fields = fallback_model_fields(event, fallback_count, secrets=diagnostics.secrets if diagnostics else ())
                    if not fields:
                        continue
                    fallback_count = fields['fallback_count']
                    if replay:
                        continue
                    if diagnostics:
                        previous_route = diagnostics.summary.get('model_route')
                        diagnostics.update(**fields, model_fallback_reason=fields['fallback_reason'],
                                           model_fallback_from=previous_route)
                        diagnostics.event('model_fallback', from_route=previous_route, route=fields['model_route'],
                                          model=fields['actual_model'], reason=fields['fallback_reason'])
                    await ChatTask.filter(id=task.id, status__in=['running', 'waiting_input']).update(**fields)
                elif event.get('type') == 'execution_trace' and task.runtime_context is not None:
                    trace = task.runtime_context.setdefault('execution_trace', [])
                    if len(trace) < 100 and isinstance(event.get('id'), str):
                        trace.append({key: event[key] for key in ['id', 'command', 'result', 'is_error'] if key in event})
                elif event.get('type') == 'creator_validation' and task.runtime_context is not None:
                    task.runtime_context['format_validation'] = {
                        'format_valid': event.get('format_valid') is True,
                        'errors': [str(item)[:2000] for item in (event.get('errors') or [])[:20]],
                        'repair_attempts': min(2, max(0, int(event.get('repair_attempts', 0))))}
                    if diagnostics:
                        diagnostics.event('creator_validation', **task.runtime_context['format_validation'])
                elif event.get('type') == 'result':
                    if task.runtime_context is not None:
                        task.runtime_context['metrics'] = event.get('metrics', {})

                    result = event.get('text') or response
                    if not isinstance(result, str) or len(result) > 500000:
                        raise RuntimeError('回复超过长度上限')
                elif event.get('type') == 'summary':
                    text, until = event.get('text'), event.get('until')
                    if isinstance(text, str) and isinstance(until, int) and len(text) <= 12000:
                        async with in_transaction() as conn:
                            current = await ChatConversation.filter(id=task.conversation_id).using_db(conn).select_for_update().first()
                            if current and current.state == 0 and current.generation == task.generation and \
                               await ChatTask.filter(id=task.id, status='running').using_db(conn).exists():
                                await write_history_events(user_id, task.conversation_id, [
                                    {'type': 'summary', 'generation': task.generation, 'content': text}])
                                current.summary_message_id = until
                                await current.save(using_db=conn, update_fields=['summary_message_id'])
                        schedule_history(user_id, task.conversation_id)
                if cursor and not replay and kind in ('summary', 'question_ack', 'model_fallback', 'session'):
                    await flush_response()
                    save_json(cursor, {'line': position})
    except (Exception, asyncio.CancelledError):
        # Preserve already received text on errors, without replacing the original cause.
        try:
            async with asyncio.timeout(1):
                await flush_response()
        except Exception as flush_error:
            if diagnostics:
                diagnostics.event('partial_response_flush_failed', error_type=type(flush_error).__name__)
            LOGGER.warning('任务异常时正文刷新失败: task_id={}, type={}', getattr(task, 'id', None), type(flush_error).__name__)
        raise
    await flush_response()
    return result



async def _watch_cancel(process, task_id, container_name):
    last_heartbeat = time.monotonic() - 10
    failures = 0
    while process.returncode is None:
        await asyncio.sleep(_HEARTBEAT_POLL_SECONDS)
        try:
            # Bound database I/O, not Docker cleanup. A reconnect must not end the watcher.
            async with asyncio.timeout(_HEARTBEAT_QUERY_TIMEOUT):
                active = await ChatTask.filter(id=task_id, status__in=['running', 'waiting_input']).exists()
                if active and time.monotonic() - last_heartbeat >= 10:
                    await ChatTask.filter(id=task_id, status__in=['running', 'waiting_input']).update(heartbeat_at=datetime.now())
                    last_heartbeat = time.monotonic()
        except (DBConnectionError, OperationalError, TimeoutError) as exc:
            failures += 1
            if failures == 1 or failures % 30 == 0:
                record_event(task_id, 'heartbeat_query_retry', error_type=type(exc).__name__, message=str(exc), failures=failures)
                LOGGER.warning('悬浮窗心跳查询暂时失败，将重试: task_id={}, type={}, failures={}',
                               task_id, type(exc).__name__, failures)
            continue
        if failures:
            record_event(task_id, 'heartbeat_query_resumed', failures=failures)
            LOGGER.info('悬浮窗心跳查询已恢复: task_id={}, failures={}', task_id, failures)
            failures = 0
        if not active:
            try:
                TaskDiagnostics(task_id).event('watcher_requested_stop', reason='task_no_longer_running_or_waiting')
            except (OSError, ValueError):
                LOGGER.error('无法记录任务停止原因: task_id={}', task_id)
            try:
                await _remove_container(container_name)
            finally:
                if process.returncode is None:
                    record_event(task_id, 'docker_client_kill_requested', source='cancel_watcher')
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
            return


def _watcher_finished(watcher, process, task_id):
    if watcher.cancelled() or watcher.exception() is None:
        return
    LOGGER.error('悬浮窗心跳监视器异常退出: task_id={}, type={}', task_id, type(watcher.exception()).__name__)
    try:
        TaskDiagnostics(task_id).exception(watcher.exception(), 'heartbeat_watcher')
    except (OSError, ValueError):
        pass
    if process.returncode is None:
        record_event(task_id, 'docker_client_kill_requested', source='heartbeat_watcher_failure')
        try:
            process.kill()
        except ProcessLookupError:
            pass


async def _remove_container(name, *, container_id=None):
    cleanup = None
    try:
        await capture_container(name, logs=True)
        await capture_container(name)
        async with asyncio.timeout(20):
            cleanup = await asyncio.create_subprocess_exec('docker', 'rm', '--force', container_id or name,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            _, stderr = await cleanup.communicate()
        TaskDiagnostics(int(name.rsplit('-', 1)[1])).event('container_remove_finished', returncode=cleanup.returncode,
                                                         stderr=stderr.decode('utf8', errors='replace'))
        return cleanup.returncode == 0 or (cleanup.returncode == 1 and b'No such container' in stderr)
    except Exception as exc:
        record_event(int(name.rsplit('-', 1)[1]), 'container_remove_failed',
                     error_type=type(exc).__name__, message=str(exc))
        return False
    finally:
        if cleanup is not None and cleanup.returncode is None:
            record_event(int(name.rsplit('-', 1)[1]), 'docker_remove_client_kill_requested')
            try:
                cleanup.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(cleanup.wait(), timeout=3)
            except TimeoutError:
                LOGGER.warning('容器清理客户端未及时退出: container={}', name)


async def recover_stale_tasks():
    cutoff = datetime.now() - timedelta(minutes=2)
    rows = await ChatTask.filter(status__in=['running', 'waiting_input', 'cancelling', 'recovering'],
        worker_host=socket.gethostname(), heartbeat_at__lt=cutoff).limit(50)
    for row in rows:
        worker = _active_workers.get(row.id)
        # Stale DB timestamps alone do not prove a local executor has died.
        # Explicit cancellation and incomplete cleanup must still be recovered.
        if row.status in ('running', 'waiting_input') and worker is not None and not worker.done():
            continue
        if row.status in ('running', 'waiting_input', 'cancelling') and _recoverable(row):
            start_task(row.id)
            continue
        if row.status != 'recovering':
            updates = {'status': 'recovering'}
            if row.status == 'cancelling':
                updates['error'] = STOP_REQUESTED
            claimed = await ChatTask.filter(id=row.id, status=row.status, heartbeat_at=row.heartbeat_at).update(**updates)
            if not claimed:
                continue
        record_event(row.id, 'stale_recovery_cleanup_requested', previous_status=row.status,
                     previous_heartbeat=row.heartbeat_at)
        if await _remove_container(f'floating-chat-{row.id}'):
            try:
                diagnostics = TaskDiagnostics(row.id)
                diagnostics.event('stale_task_recovery', previous_status=row.status, previous_error=row.error,
                                  previous_heartbeat=row.heartbeat_at)
                work_root = (Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve() / 'chat_work').resolve()
                if work_root.is_dir():
                    for path in work_root.glob(f'task-{row.id}-*'):
                        if not path.is_symlink() and path.is_dir() and path.resolve().is_relative_to(work_root):
                            await asyncio.to_thread(diagnostics.preserve_output, path)
                            if diagnostics.healthy:
                                await asyncio.to_thread(shutil.rmtree, path)
                diagnostics.update(status='cancelled' if row.error == STOP_REQUESTED else 'failed',
                                   container_cleanup_ok=True, output_retention_pending=False, recovered=True)
                if not diagnostics.healthy:
                    continue
            except (OSError, ValueError) as exc:
                LOGGER.error('恢复任务现场留存失败，保留原目录: task_id={}, type={}', row.id, type(exc).__name__)
                continue
            from applications.chat.models.creator_model import ChatUserQuestion
            await ChatUserQuestion.filter(task_id=row.id, status__in=['pending', 'submitted']).update(status='cancelled')
            try:
                await asyncio.to_thread(retain_task_uploads, row.id)
            except OSError:
                LOGGER.warning('恢复任务时无法更新附件保留时间: task_id={}', row.id)
            conversation = await ChatConversation.get_or_none(id=row.conversation_id)
            query = ChatTask.filter(id=row.id, status='recovering')
            if not conversation or conversation.state or conversation.generation != row.generation:
                await query.update(status='cancelled', error=None, finished_at=datetime.now())
            else:
                await query.filter(Q(error__isnull=True) | ~Q(error=STOP_REQUESTED)).update(
                    status='failed', error=row.error or diagnostics.summary.get('error') or '任务执行中断，请重试', finished_at=datetime.now())
                await query.filter(error=STOP_REQUESTED).update(status='cancelled', error=None, finished_at=datetime.now())
                from .creator_failures import publish_failed_outputs
                await publish_failed_outputs(row, diagnostics)


async def recover_finished_containers():
    """Finish cleanup after a crash between task completion and explicit Docker removal."""
    root = Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve() / 'chat_diagnostics'
    if not root.is_dir() or root.is_symlink():
        return
    handled = 0
    for directory in root.iterdir():
        summary_file = directory / 'summary.json'
        if directory.is_symlink() or not directory.name.isdecimal() or not summary_file.is_file() or summary_file.is_symlink():
            continue
        if summary_file.stat().st_size > 1024 * 1024 or summary_file.stat().st_mtime > time.time() - 120:
            continue
        try:
            summary = json.loads(summary_file.read_text(encoding='utf8'))
        except (OSError, ValueError):
            continue
        if (summary.get('container_cleanup_ok') is not False and not summary.get('output_retention_pending')) or summary.get('worker_host') != socket.gethostname():
            continue
        task_id = int(directory.name)
        worker = _active_workers.get(task_id)
        if worker is not None and not worker.done():
            continue
        task = await ChatTask.get_or_none(id=task_id)
        if task and task.status not in ('success', 'failed', 'cancelled'):
            continue
        handled += 1
        record_event(task_id, 'finished_container_cleanup_requested')
        if summary.get('container_cleanup_ok') or await _remove_container(f'floating-chat-{task_id}'):
            diagnostics = TaskDiagnostics(task_id)
            diagnostics.update(container_cleanup_ok=True, output_retention_pending=False)
            diagnostics.event('finished_container_recovered')
            work_root = (Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve() / 'chat_work').resolve()
            if work_root.is_dir():
                for workspace in work_root.glob(f'task-{task_id}-*'):
                    if workspace.is_symlink() or not workspace.is_dir() or not workspace.resolve().is_relative_to(work_root):
                        continue
                    try:
                        if summary.get('status') != 'success':
                            await asyncio.to_thread(diagnostics.preserve_output, workspace)
                        if diagnostics.healthy:
                            await asyncio.to_thread(shutil.rmtree, workspace)
                    except (OSError, ValueError) as exc:
                        diagnostics.exception(exc, 'recover_finished_output')
                        diagnostics.update(output_retention_pending=True)
        if handled >= 3:
            break


def _read_artifact_manifest(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        return {}
    try:
        manifest = json.loads(path.read_text(encoding='utf-8'))
        return {
            entry['file_name']: entry['type'] for entry in manifest.get('artifacts', [])
            if isinstance(entry, dict) and isinstance(entry.get('file_name'), str)
            and entry.get('type') in ('test_case', 'other')
        }
    except (ValueError, AttributeError, TypeError):
        return {}


def _collect_artifact_files(output_dir: Path, excluded_paths=()) -> list[tuple[Path, str | None]]:
    files = []
    manifest_types = {}
    for directory, _, names in output_dir.walk(follow_symlinks=False):
        relative_dir = directory.relative_to(output_dir)
        if '_artifacts.json' in names:
            for name, kind in _read_artifact_manifest(directory / '_artifacts.json').items():
                # A declaration in the root manifest takes precedence over a nested manifest.
                manifest_types.setdefault((relative_dir / name).as_posix(), kind)
        for name in names:
            path = directory / name
            if (name == '_artifacts.json' or path.relative_to(output_dir).as_posix() in excluded_paths
                    or path.is_symlink() or not path.is_file()):
                continue
            if len(files) >= 20 or path.stat().st_size > 20 * 1024 * 1024:
                raise RuntimeError('生成文件超过数量或大小限制')
            files.append(path)

    name_counts = Counter(path.name for path in files)
    return [
        (path, manifest_types.get(path.relative_to(output_dir).as_posix())
         or (manifest_types.get(path.name) if name_counts[path.name] == 1 else None))
        for path in files
    ]


def _generated_artifact_kind(file, declared_kind):
    # Only filename-matched XLSX workbooks are case deliverables. A model's
    # manifest label must neither promote TXT/logs nor bypass this explicit gate.
    name = file.stem.lower().replace('_', '').replace('-', '').replace(' ', '')
    if file.suffix.lower() != '.xlsx' or not any(marker in name for marker in ('用例', '案例', 'testcase')):
        return 'other'
    try:
        workbook, _, _, _ = read_workbook(file.read_bytes(), standard_only=True)
        workbook.close()
    except ConversationBusinessError as exc:
        raise ConversationBusinessError(f'{exc}（{file.name}）') from exc
    return 'test_case'


def _workspace(task):
    key = getattr(task, 'workspace_key', None)
    if not key or not re.fullmatch(rf'chat_work/task-{task.id}-[a-z0-9_]+', key):
        return None
    directory = Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve() / key
    if not directory.is_symlink() and directory.is_dir():
        return directory
    return None


def _recoverable(task):
    workspace = _workspace(task)
    if workspace and (workspace / 'container.json').is_file():
        return True
    if getattr(task, 'conversation_id', None) and task.status in ('running', 'cancelling'):
        info = TaskDiagnostics(task.id).summary
        return info.get('preparing') is True and info.get('conversation_id') == task.conversation_id
    return False


async def resume_tasks():
    rows = await ChatTask.filter(status__in=['running', 'waiting_input', 'cancelling'],
                                 worker_host=socket.gethostname())
    for row in rows:
        if row.id not in _active_workers and _recoverable(row):
            start_task(row.id)


async def execute_task(task_id):
    diagnostics = TaskDiagnostics(task_id)
    with claim(diagnostics.root) as acquired:
        if not acquired:
            return
        task = await ChatTask.get_or_none(id=task_id)
        if not task or (task.worker_host and task.worker_host != socket.gethostname()):
            return
        expects_uploads = bool(task.worker_host)
        if task.status == 'pending':
            diagnostics.update(preparing=True, expects_uploads=expects_uploads, conversation_id=task.conversation_id)
            if not await ChatTask.filter(id=task_id, status='pending').update(
                    status='running', started_at=datetime.now(), heartbeat_at=datetime.now(), worker_host=socket.gethostname()):
                return
            await task.refresh_from_db()
        elif task.status not in ('running', 'waiting_input', 'cancelling') or not _recoverable(task):
            return
        else:
            expects_uploads = diagnostics.summary.get('expects_uploads', True)
        async with ModelReservation(task.model, f'chat:{task.assistant_message_id}') as reservation:
            await _execute_claimed_task(task, expects_uploads, reservation)


async def _prepare_model(task, auto_model, reservation, retries, diagnostics):
    """排队期间模型可能下线。只重试选模，和后续沙箱共用同一份次数。"""
    while True:
        try:
            if auto_model and retries.used:
                environment = await reservation.reselect(set(), sandbox_model_environment)
                if not environment:
                    raise RuntimeError('当前没有可用的健康模型')
                return environment
            order = direct_order(await health(refresh=bool(retries.used)))
            return await asyncio.to_thread(sandbox_model_environment, task.model, direct_order=order)
        except RuntimeError as exc:
            if retries.exhausted:
                raise
            delay = _record_retry(retries, str(exc), diagnostics)
        # 容器尚未启动，等待期间由这里维护心跳并响应用户停止。
        for second in range(delay):
            await asyncio.sleep(1)
            running = ChatTask.filter(id=task.id, status='running')
            if not await running.exists():
                raise RuntimeError('任务已停止')
            if (second + 1) % 10 == 0:
                await running.update(heartbeat_at=datetime.now())


async def _execute_claimed_task(task, expects_uploads, reservation):
    retries = debug_retry.DebugRetries()
    task_id = task.id
    process = watcher = session = None
    detached = False
    name = None
    temporary = None
    final_dir = None
    diagnostics = None
    stderr_reader = None
    succeeded = False
    returncode = None
    phase = 'prepare_request'
    try:
        diagnostics = TaskDiagnostics(task_id)
        diagnostics.event('task_started', conversation_id=task.conversation_id, generation=task.generation,
                          task_type=task.task_type, worker_host=socket.gethostname())
        diagnostics.update(status='running', conversation_id=task.conversation_id, generation=task.generation,
                           worker_host=socket.gethostname())
        conversation = await ChatConversation.get(id=task.conversation_id)
        diagnostics.update(owner_user_id=conversation.user_id)
        name = f'floating-chat-{task.id}'
        temporary = _workspace(task)
        if temporary:
            session = SandboxSession(temporary, name)
            if not session.record or ('id' not in session.record and await session.inspect() is None):
                # The previous owner never started a container. Restage only these inputs.
                await asyncio.to_thread(shutil.rmtree, temporary)
                temporary = session = None
        if conversation.state or conversation.generation != task.generation:
            raise RuntimeError('会话已清空')
        if task.status == 'cancelling':
            raise RuntimeError('任务已取消')
        if temporary:
            input_dir, output_dir = temporary / 'input', temporary / 'output'
            request = json.loads((input_dir / 'request.json').read_text(encoding='utf8'))
            retries = debug_retry.DebugRetries(request.get('retries_used', 0))
            retries.history = session.record['history']
            command = environment = None
            diagnostics.event('sandbox_reattached', container=name)
        else:
            if expects_uploads and not task_upload_dir(task.id).is_dir():
                raise RuntimeError('附件已失效，请重新上传')
            request, packages = await build_request(task, conversation)
            phase = 'select_model'
            environment = await _prepare_model(task, request.get('auto_model'), reservation, retries, diagnostics)
            request['retries_used'] = retries.used
            diagnostics.set_secrets(environment)
            fields = initial_model_fields(environment)
            await ChatTask.filter(id=task.id, status='running').update(**fields)
            diagnostics.update(model=environment.get('OPENAI_MODEL'), **fields,
                               output_token_limit=environment.get('AGENT_MAX_OUTPUT_TOKENS', str(DEFAULT_MODEL_OUTPUT_TOKENS)),
                               execution_timeout_seconds=PROJECT_CONFIG.CHAT_SANDBOX_TIMEOUT_SECONDS)
            for variable, setting in (('PIP_INDEX_URL', PROJECT_CONFIG.CHAT_PIP_INDEX_URL),
                                      ('PIP_TRUSTED_HOST', PROJECT_CONFIG.CHAT_PIP_TRUSTED_HOST),
                                      ('NPM_CONFIG_REGISTRY', PROJECT_CONFIG.CHAT_NPM_REGISTRY)):
                if value := setting.strip():
                    environment[variable] = value
            request['model'] = environment['OPENAI_MODEL']

            phase = 'prepare_sandbox'
            work_root = Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve() / 'chat_work'
            work_root.mkdir(parents=True, exist_ok=True)
            temporary = Path(tempfile.mkdtemp(prefix=f'task-{task.id}-', dir=work_root))
            input_dir, output_dir = temporary / 'input', temporary / 'output'
            input_dir.mkdir(); output_dir.mkdir()
            runtime = Path(__file__).resolve().parents[3] / 'services' / 'sandbox_agents.py'
            shutil.copyfile(runtime, input_dir / 'keenrobot_sandbox_agents.py')
            shutil.copyfile(debug_retry.__file__, input_dir / 'keenrobot_debug_retry.py')
            from .creator_service import stage_creator
            await asyncio.to_thread(stage_creator, task.runtime_context, input_dir)
            await ChatTask.filter(id=task.id, status='running').update(workspace_key=temporary.relative_to(Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve()).as_posix(), runtime_context=task.runtime_context)
            await asyncio.to_thread(stage_skill_packages, packages, input_dir)
            request['attachments'] = await stage_attachments(task, input_dir)
            request['previous_artifacts'], history_mounts = await stage_previous_artifacts(task, input_dir)
            from applications.chat.services.page_context import request_snapshots
            snapshot_events = await asyncio.to_thread(history_store().read, conversation.user_id, conversation.id)
            snapshots = request_snapshots(snapshot_events, task.generation)
            expected = snapshots.get(task.id, {}).get('attachments', [])
            if Counter(entry['file_name'] for entry in request['attachments']) != Counter(expected):
                raise RuntimeError('附件已失效，请重新上传')
            request['previous_attachments'], attachment_mounts = await stage_previous_attachments(task, input_dir, snapshots)
            history_mounts.extend(attachment_mounts)
            (input_dir / 'request.json').write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
            diagnostics.append('request.json', json.dumps(request, ensure_ascii=False, default=str))
            diagnostics.update(workspace_key=temporary.relative_to(Path(PROJECT_CONFIG.OUTPUT_DATAGRAM_DIR).resolve()).as_posix())
            await asyncio.to_thread(prepare_sandbox_permissions, input_dir, output_dir)
            sandbox = Path(__file__).resolve().parents[1] / 'sandbox'
            if os.environ.get('DOCKER_SHARED_HOST_DIR'):
                sandbox = Path(shutil.copytree(sandbox, temporary / 'skill'))
            command = sandbox_command(name, sandbox, input_dir, output_dir, environment, history_mounts) if history_mounts else sandbox_command(name, sandbox, input_dir, output_dir, environment)
            session = SandboxSession(temporary, name)
            session.prepare(vision=environment.get('AGENT_USE_VISION') == 'true', history=retries.history)

        async def refresh_routes(failed):
            return await reservation.reselect(failed, sandbox_model_environment, vision=session.record['vision'])

        if not await ChatTask.filter(id=task.id, status__in=['running', 'waiting_input']).exists():
            raise RuntimeError('任务已取消')
        process = await session.follow(command, environment)
        diagnostics.update(container_cleanup_ok=False, preparing=False)
        process.stdin = ReplyFiles(input_dir)
        phase = 'model_execution'
        diagnostics.event('docker_client_started', container=name, pid=process.pid)
        stderr_reader = asyncio.create_task(drain_stderr(process.stderr, diagnostics))
        watcher = asyncio.create_task(_watch_cancel(process, task.id, name))
        watcher.add_done_callback(lambda completed: _watcher_finished(completed, process, task.id))
        try:
            budget = None if getattr(session, 'finished', False) else PROJECT_CONFIG.CHAT_SANDBOX_TIMEOUT_SECONDS
            if budget is not None:
                waited = (getattr(task, 'waiting_duration_ms', 0) or 0) / 1000
                if getattr(task, 'waiting_since', None):
                    waited += (datetime.now(task.waiting_since.tzinfo) - task.waiting_since).total_seconds()
                budget = max(1, budget - session.elapsed + waited)
            async with asyncio.timeout(budget) as task_timeout:
                answer = await _read_events(process, task, task.assistant_message_id,
                                            {s['id'] for s in request['skills']}, conversation.user_id,
                                            input_dir=input_dir, task_timeout=task_timeout, diagnostics=diagnostics,
                                            retries=retries, refresh_routes=refresh_routes if request.get('auto_model') else None)
                returncode = await session.exit_code(process)
                diagnostics.event('docker_client_finished', returncode=returncode, result_received=answer is not None)
                diagnostics.update(docker_exit_code=returncode, result_received=answer is not None)
        except TimeoutError:
            if not task_timeout.expired():
                raise
            raise RuntimeError(f'对话容器超过任务执行时限 {PROJECT_CONFIG.CHAT_SANDBOX_TIMEOUT_SECONDS} 秒') from None
        if returncode or answer is None:
            raise RuntimeError(f'对话沙箱已退出：Docker退出码={returncode}，收到最终结果={answer is not None}')
        phase = 'artifact_validation'
        excluded_paths = {'skill.zip'} if task.runtime_context else set()
        files = await asyncio.to_thread(_collect_artifact_files, output_dir, excluded_paths)
        final_dir = artifact_root() / 'conversations' / conversation.id / str(task.generation) / str(task.id)
        # Files are still private until the task and artifact rows commit together.
        final_dir.mkdir(parents=True, exist_ok=True)
        staged = []
        for file, declared_kind in files:
            filename = file.name
            kind = await asyncio.to_thread(_generated_artifact_kind, file, declared_kind)
            suffix = file.suffix.lower()
            safe_name = uuid.uuid5(uuid.NAMESPACE_URL, file.relative_to(output_dir).as_posix()).hex
            if len(os.fsencode(suffix)) <= 255 - len(safe_name):
                safe_name += suffix
            shutil.copyfile(file, final_dir / safe_name)
            key = (final_dir / safe_name).relative_to(artifact_root()).as_posix()
            staged.append((filename, key, kind))
        generated_artifact_ids = []
        async with in_transaction() as conn:
            current = await ChatConversation.filter(id=conversation.id).using_db(conn).select_for_update().first()
            running = await ChatTask.filter(id=task.id, status='running').using_db(conn).select_for_update().first()
            if not current or current.state or current.generation != task.generation or not running:
                raise RuntimeError('会话已清空或任务已取消')
            if task.runtime_context:
                from .creator_service import register_package
                phase = 'package_validation'
                context = task.runtime_context
                if context.get('mode') != 'create':
                    raise RuntimeError('本期暂不开放技能评测和优化')
                archive = output_dir / 'skill.zip'
                if archive.is_file() and not archive.is_symlink():
                    if archive.stat().st_size > 50 * 1024 * 1024:
                        raise RuntimeError('生成技能包超过50MB')
                    await register_package(task, archive.read_bytes(), conversation.user_id, context, conn)
            existing = await ChatMessage.filter(id=task.assistant_message_id).using_db(conn).select_for_update().first()
            if existing:
                if not existing.unread and answer:
                    existing.unread = True
                await write_history_events(conversation.user_id, conversation.id, [
                    {'type': 'message_content', 'generation': task.generation, 'message_id': existing.id, 'content': answer}])
                await existing.save(using_db=conn, update_fields=['unread'])
            for filename, key, kind in staged:
                artifact = await ChatArtifact.create(task_id=task.id, file_name=filename, storage_key=key,
                                          artifact_type=kind, using_db=conn)
                if kind == "test_case":
                    generated_artifact_ids.append(artifact.id)
            running.runtime_context = task.runtime_context
            running.status = 'success'; running.finished_at = datetime.now()
            await running.save(using_db=conn, update_fields=['status', 'finished_at', 'runtime_context'])
            final_dir = None
        succeeded = True
        diagnostics.update(status='success')
        phase = 'artifact_postprocess'
        from applications.conversation.services.artifact_case_groups import prepare_generated_case_groups
        for artifact_id in generated_artifact_ids:
            await prepare_generated_case_groups(artifact_id)
        schedule_history(conversation.user_id, conversation.id)
    except (asyncio.CancelledError, HandoffPending) as exc:
        detached = True
        if diagnostics:
            diagnostics.event('backend_detached', phase=phase, reason=type(exc).__name__)
        if not session and not succeeded:
            await ChatTask.filter(id=task_id, status='running').update(
                status='pending', worker_host=socket.gethostname() if expects_uploads else None, workspace_key=None)
            if temporary:
                shutil.rmtree(temporary, ignore_errors=True)
        if isinstance(exc, asyncio.CancelledError):
            raise
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        context = [f'任务ID={task_id}', f'阶段={phase}']
        if diagnostics:
            diagnostics.exception(exc, phase)
            diagnostics.update(status='postprocess_failed' if succeeded else 'failed', preparing=False)
            if phase == 'model_execution':
                route = diagnostics.summary.get('model_route')
                model = diagnostics.summary.get('actual_model') or diagnostics.summary.get('model')
                if route and model:
                    context.extend([f'链路={"CCR" if route == "ccr" else "直连"}', f'模型={model}'])
                if reason := diagnostics.summary.get('model_fallback_reason'):
                    labels = {('ccr', 'direct'): 'CCR 切换直连原因', ('direct', 'ccr'): '直连切换 CCR 原因'}
                    label = labels.get((diagnostics.summary.get('model_fallback_from'), route), '切换模型原因')
                    detail += f'；{label}：' + str(reason)[:600]
        LOGGER.warning('悬浮窗任务执行失败: task_id={}, type={}', task_id, type(exc).__name__)
        try:
            error = '；'.join([*context, detail])
            if retries.history:
                error = error[:2000] + '；重试记录：' + '；'.join(retries.history)
            if diagnostics:
                error = diagnostics.redact(error)
            await ChatTask.filter(id=task_id, status__in=['running', 'waiting_input']).update(
                status='failed', error=error[:3000], finished_at=datetime.now())
        except Exception as db_exc:
            # Retain an exited sandbox until we can commit the terminal state.
            detached = bool(session and session.record and session.record.get('id'))
            if diagnostics:
                diagnostics.exception(db_exc, 'save_failure_status')
    finally:
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if process and process.returncode is None:
            if diagnostics:
                diagnostics.event('docker_client_kill_requested', source='execute_task_finally', phase=phase)
            try:
                process.kill()
                await asyncio.wait_for(process.wait(), timeout=5)
            except (ProcessLookupError, TimeoutError):
                pass
        cleanup_ok = True
        if not detached and session and session.record and session.record.get('id'):
            if diagnostics:
                diagnostics.event('container_cleanup_requested', source='execute_task_finally', succeeded=succeeded)
            cleanup_ok = await _remove_container(name, container_id=session.record['id'])
        if stderr_reader:
            try:
                await asyncio.wait_for(asyncio.shield(stderr_reader), timeout=3)
            except (Exception, asyncio.CancelledError) as exc:
                if diagnostics:
                    diagnostics.event('stderr_reader_incomplete', error_type=type(exc).__name__, message=str(exc))
                stderr_reader.cancel()
                await asyncio.gather(stderr_reader, return_exceptions=True)
        if not detached:
            await _finalize_task(task, diagnostics, succeeded, cleanup_ok, temporary, final_dir, returncode)


async def _finalize_task(task, diagnostics, succeeded, cleanup_ok, temporary, final_dir, returncode):
    task_id = task.id
    preserved = succeeded
    if diagnostics:
        diagnostics.update(container_cleanup_ok=cleanup_ok,
                           docker_exit_code=returncode)
    if not succeeded and cleanup_ok and diagnostics:
        try:
            if temporary:
                await asyncio.to_thread(diagnostics.preserve_output, temporary)
            preserved = diagnostics.healthy
            from .creator_failures import publish_failed_outputs
            await publish_failed_outputs(task, diagnostics)
            LOGGER.info('失败任务现场已留存: task_id={}, directory={}', task_id, diagnostics.root)
        except Exception as exc:
            diagnostics.exception(exc, 'preserve_failed_output')
            preserved = False
    if not cleanup_ok or not preserved:
        # Do not move live output, or delete the only copy when persistence failed.
        if diagnostics:
            diagnostics.event('workspace_retained', workspace=str(temporary), cleanup_ok=cleanup_ok)
            diagnostics.update(output_retention_pending=not succeeded)
        temporary = None
        final_dir = None
    try:
        await asyncio.to_thread(retain_task_uploads, task_id)
        from applications.chat.models.creator_model import ChatUserQuestion
        await ChatUserQuestion.filter(task_id=task_id, status__in=['pending', 'submitted']).update(status='cancelled')
        if cleanup_ok:
            cancelled = await ChatTask.filter(id=task_id, status='cancelling').update(status='cancelled', error=None, finished_at=datetime.now())
            if cancelled and diagnostics:
                diagnostics.update(status='cancelled')
        else:
            query = ChatTask.filter(id=task_id)
            recovery = dict(status='recovering', heartbeat_at=datetime.now() - timedelta(minutes=3),
                            worker_host=socket.gethostname())
            await query.filter(status='cancelling').update(**recovery, error=STOP_REQUESTED)
            await query.filter(status='failed').update(**recovery)
    except Exception as exc:
        if diagnostics:
            diagnostics.exception(exc, 'finalize_database_cleanup')
    if final_dir and final_dir.exists():
        shutil.rmtree(final_dir, ignore_errors=True)
    if temporary and temporary.exists():
        shutil.rmtree(temporary, ignore_errors=True)
