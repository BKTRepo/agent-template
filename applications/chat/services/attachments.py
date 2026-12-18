"""短期上传文件及同一会话内的复用。"""
import asyncio
from collections import Counter, defaultdict, deque
import os
import re
import shutil
import socket
import stat
import tempfile
import time
from pathlib import Path

from fastapi import HTTPException
from applications.chat.models.chat_model import ChatTask
from services.docker_paths import docker_source

ALLOWED_SUFFIXES = {'.pdf', '.docx', '.xlsx', '.txt', '.md', '.json', '.csv', '.py', '.js', '.sql', '.sh', '.png', '.jpg', '.jpeg'}
MAX_FILE_SIZE = 20 * 1024 * 1024
MAX_TOTAL_SIZE = 100 * 1024 * 1024
UPLOAD_RETENTION_SECONDS = 24 * 60 * 60
MAX_PREVIOUS_ATTACHMENTS = 50
SHARED_UPLOAD_ROOT = Path('/data/chat-uploads')


def upload_root():
    return Path(__file__).resolve().parents[1] / 'chat_uploads'


def task_upload_dir(task_id):
    return upload_root() / f'task-{int(task_id)}'


async def save_uploads(files):
    if not files or len(files) > 10:
        raise HTTPException(400, '请选择1至10个附件')
    root = upload_root()
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix='staging-', dir=root))
    total = 0
    try:
        for index, file in enumerate(files):
            name = (file.filename or '').replace('\\', '/').split('/')[-1].strip()
            if not name or len(name) > 255 or re.search(r'[\x00-\x1f\x7f]', name) or Path(name).suffix.lower() not in ALLOWED_SUFFIXES:
                raise HTTPException(400, '文件名或文件类型不支持')
            target = directory / str(index) / name
            target.parent.mkdir()
            size = 0
            with target.open('wb') as dst:
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    total += len(chunk)
                    if size > MAX_FILE_SIZE or total > MAX_TOTAL_SIZE:
                        raise HTTPException(413, '单个附件不能超过20MB，合计不能超过100MB')
                    dst.write(chunk)
            if not size:
                raise HTTPException(400, '附件不能为空')
            # 任务目录由 mkdtemp 隔离，只有单个只读文件会挂载给沙箱用户。
            target.chmod(0o644)
        return directory
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    finally:
        for file in files:
            await file.close()


def remove_task_uploads(task_id):
    path = task_upload_dir(task_id)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)


def retain_task_uploads(task_id):
    """从任务结束开始计算保留时间。"""
    path = task_upload_dir(task_id)
    if path.is_dir() and not path.is_symlink():
        os.utime(path, None)


def _fresh_upload_files(root):
    if root.is_symlink() or not root.is_dir() or time.time() - root.stat().st_mtime >= UPLOAD_RETENTION_SECONDS:
        raise ValueError('expired')
    for folder in sorted(root.iterdir()):
        if folder.is_symlink() or not folder.is_dir() or not folder.name.isdecimal():
            raise ValueError('invalid')
        for file in folder.iterdir():
            if file.is_symlink() or not file.is_file():
                raise ValueError('invalid')
            yield file


def copy_retry_uploads(task_id, expected_names):
    """只复制当前任务的附件，缺失、过期或不完整时明确失败。"""
    source = task_upload_dir(task_id)
    staging = None
    try:
        if Counter(file.name for file in _fresh_upload_files(source)) != Counter(expected_names):
            raise ValueError('missing')
        staging = Path(tempfile.mkdtemp(prefix='staging-', dir=upload_root()))
        shutil.copytree(source, staging, dirs_exist_ok=True)
        return staging
    except (OSError, ValueError, shutil.Error):
        if staging:
            shutil.rmtree(staging, ignore_errors=True)
        raise HTTPException(410, '附件已失效，请重新上传') from None


async def stage_attachments(task, input_dir):
    source_root = task_upload_dir(task.id)
    if not source_root.exists():
        return []
    entries = []
    for folder in sorted(source_root.iterdir()):
        if not folder.is_dir() or folder.is_symlink() or not folder.name.isdecimal():
            raise ValueError('附件目录无效')
        for source in folder.iterdir():
            if not source.is_file() or source.is_symlink():
                raise ValueError('附件文件无效')
            target = input_dir / 'attachments' / folder.name / source.name
            target.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(shutil.copyfile, source, target)
            entries.append({'file_name': source.name, 'path': f'/input/attachments/{folder.name}/{source.name}'})
    return entries


async def stage_previous_attachments(task, input_dir, snapshots):
    """只读挂载当前会话代次的历史上传，返回模型可读和已失效的文件。"""
    expected = []
    for task_id in sorted(snapshots, reverse=True):
        if task_id >= task.id:
            continue
        for name in snapshots[task_id].get('attachments', []):
            expected.append((task_id, name))
            if len(expected) == MAX_PREVIOUS_ATTACHMENTS:
                break
        if len(expected) == MAX_PREVIOUS_ATTACHMENTS:
            break
    if not expected:
        return [], []

    local_tasks = await ChatTask.filter(
        id__in={task_id for task_id, _ in expected},
        conversation_id=task.conversation_id, generation=task.generation,
        status__in=('success', 'failed', 'cancelled'), worker_host=socket.gethostname(),
    ).values_list('id', flat=True)
    return await asyncio.to_thread(_mount_previous_attachments, expected, local_tasks, input_dir)


def _mount_previous_attachments(expected, local_tasks, input_dir):
    files_by_task = {}
    for task_id in local_tasks:
        try:
            files = defaultdict(deque)
            for source in _fresh_upload_files(task_upload_dir(task_id)):
                files[source.name].append(source)
            files_by_task[task_id] = files
        except (OSError, ValueError):
            continue

    entries, mounts = [], []
    for index, (task_id, name) in enumerate(expected):
        item = {'task_id': task_id, 'file_name': name, 'status': 'unavailable'}
        entries.append(item)
        sources = files_by_task.get(task_id, {}).get(name)
        if not sources:
            continue
        source = sources.popleft()
        try:
            info = source.stat(follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_SIZE
                    or not (info.st_mode & 0o004 or info.st_uid == 65534 and info.st_mode & 0o400
                            or info.st_gid == 65534 and info.st_mode & 0o040)):
                continue
            if os.environ.get('DOCKER_SHARED_HOST_DIR'):
                shared = SHARED_UPLOAD_ROOT / source.relative_to(upload_root())
                if not shared.samefile(source):
                    continue
                source = docker_source(shared)
            suffix = Path(name).suffix.lower()
            if suffix not in ALLOWED_SUFFIXES:
                continue
            relative = f'previous-attachments/{task_id}/{index}/file{suffix}'
            placeholder = input_dir / relative
            placeholder.parent.mkdir(parents=True, exist_ok=True)
            placeholder.touch()
            destination = f'/input/{relative}'
            item.update(status='available', path=destination)
            mounts.append((source, destination))
        except (OSError, ValueError):
            continue
    return entries, mounts


async def cleanup_uploads():
    root = upload_root()
    if not root.is_dir():
        return
    for path in root.iterdir():
        if path.is_symlink() or not path.is_dir():
            continue
        if path.name.startswith('staging-'):
            # 请求被进程中断留下的未提交上传目录。
            if time.time() - path.stat().st_mtime > 86400:
                await asyncio.to_thread(shutil.rmtree, path)
        elif path.name.startswith('task-') and path.name[5:].isdecimal():
            task = await ChatTask.get_or_none(id=int(path.name[5:]))
            # 目录属于当前主机；只有任务结束或数据库记录已消失才清理。
            if (not task and time.time() - path.stat().st_mtime > 3600) or (
                    task and task.worker_host == socket.gethostname() and task.status in ('success', 'failed', 'cancelled')
                    and time.time() - path.stat().st_mtime >= UPLOAD_RETENTION_SECONDS):
                await asyncio.to_thread(shutil.rmtree, path)
