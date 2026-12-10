"""Expose retained Creator files to their owner after a stopped sandbox fails."""
import asyncio
import hashlib
from pathlib import Path
import shutil

from tortoise.transactions import in_transaction
from applications.chat.models.chat_model import ChatArtifact, ChatConversation, ChatTask
from .artifacts import artifact_root
from .creator_service import register_package


async def publish_failed_outputs(task, diagnostics):
    if not task.runtime_context:
        return
    async with in_transaction() as db:
        conversation = await ChatConversation.filter(id=task.conversation_id).using_db(db).select_for_update().first()
        current = await ChatTask.filter(id=task.id).using_db(db).select_for_update().first()
        if (not conversation or conversation.state or conversation.generation != task.generation or not current
                or current.status not in ('failed', 'recovering') or current.error == '用户请求停止'):
            return
        for directory in sorted(diagnostics.root.glob('output*')):
            if directory.is_symlink() or not directory.is_dir():
                continue
            archive = directory / 'skill.zip'
            if archive.is_file() and not archive.is_symlink() and archive.stat().st_size <= 50 * 1024 * 1024:
                package = await register_package(task, archive.read_bytes(), conversation.user_id, task.runtime_context, db)
                package.validation_result = {**package.validation_result, 'runtime_error': current.error or '沙箱运行异常'}
                await package.save(using_db=db, update_fields=['validation_result'])
            for path in directory.rglob('*'):
                if (path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(directory.resolve())
                        or path.name == 'skill.zip' or path.stat().st_size > 20 * 1024 * 1024):
                    continue
                await _publish_file(task, conversation, path, path.relative_to(directory).as_posix(), db)
        # Only redacted diagnostics; request/environment snapshots are never user downloads.
        text = diagnostics.redact(current.error or '沙箱运行异常') + '\n'
        for name in ('stderr.log', 'container.log'):
            path = diagnostics.root / name
            if path.is_file() and not path.is_symlink():
                text += f'\n--- {name} ---\n' + diagnostics.redact(path.read_text(encoding='utf-8', errors='replace'))
        log = diagnostics.root / 'execution-log.txt'
        log.write_text(text, encoding='utf-8')
        await _publish_file(task, conversation, log, '运行日志.txt', db)


async def _publish_file(task, conversation, source, name, db):
    digest = await asyncio.to_thread(lambda: hashlib.sha256(source.read_bytes()).hexdigest())
    directory = artifact_root() / 'conversations' / conversation.id / str(task.generation) / str(task.id)
    directory.mkdir(parents=True, exist_ok=True)
    suffix = Path(name).suffix
    if len(suffix.encode()) > 32:
        suffix = ''
    target = directory / ('retained-' + hashlib.sha256(name.encode()).hexdigest()[:16] + '-' + digest + suffix)
    if not target.exists():
        await asyncio.to_thread(shutil.copyfile, source, target)
    key = target.relative_to(artifact_root()).as_posix()
    await ChatArtifact.get_or_create(task_id=task.id, storage_key=key,
        defaults={'file_name': name, 'artifact_type': 'other'}, using_db=db)
