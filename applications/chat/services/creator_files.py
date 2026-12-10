"""Edit Creator ZIPs using the existing artifact format adapters, never ChatArtifact rows."""
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED, BadZipFile
import uuid

from fastapi import HTTPException
from tortoise.transactions import in_transaction

from applications.chat.models.creator_model import SkillCreatorPackage
from applications.conversation.exceptions import ConversationBusinessError
from applications.conversation.services.artifact_documents import save_document
from applications.conversation.services.artifact_formats import ordinary_detail, save_text
from applications.conversation.services.artifact_mock import Artifact, MAX_FILE_BYTES
from applications.conversation.services.artifact_spreadsheet import save_sheet, sheet_page
from common.skill_validation import read_archive, safe_relative_path
from .creator_storage import put_file, read_file


def current_package(row):
    saved = row.parsed_metadata.get('saved_package')
    if isinstance(saved, dict):
        return saved
    return {'storage_key': row.storage_key, 'sha256': row.sha256,
            'manifest': row.manifest, 'metadata': row.parsed_metadata,
            'validation': row.validation_result, 'revision': 0}


def package_bytes(row):
    current = current_package(row)
    return read_file(current['storage_key'], current['sha256'])


def file_content(row, file_key, package_hash=None, base_hash=None):
    try:
        safe_relative_path(file_key)
    except ValueError:
        raise HTTPException(422, '包内文件路径无效') from None
    current = current_package(row)
    if package_hash is not None and current['sha256'] != package_hash:
        raise HTTPException(409, '技能包已被修改，请重新打开文件后再操作')
    try:
        files = read_archive(package_bytes(row))
    except (ValueError, BadZipFile) as exc:
        raise HTTPException(422, '技能包结构无法读取，请导出原始包查看') from exc
    if file_key not in files:
        raise HTTPException(404, '文件不存在')
    content = files[file_key]
    if base_hash is not None and sha256(content).hexdigest() != base_hash:
        raise HTTPException(409, '文件已被修改，请重新打开后再操作')
    return content, files


def describe_file(row, file_key, content):
    artifact = Artifact(row.id, Path(file_key).stem, Path(file_key), Path(file_key).suffix[1:].lower(), 'other')
    if len(content) > MAX_FILE_BYTES:
        detail = {'artifact_id': row.id, 'name': artifact.name, 'file_type': artifact.file_type,
                  'is_test_case': False, 'base_hash': sha256(content).hexdigest(), 'editor': 'download'}
    else:
        detail = ordinary_detail(artifact, content)
    return {**detail, 'package_hash': current_package(row)['sha256'],
            'file_key': file_key, 'created_at': row.created_at.isoformat()}


def preview_file(row, file_key):
    content, _ = file_content(row, file_key)
    return describe_file(row, file_key, content)


def preview_sheet(row, file_key, package_hash, base_hash, index, offset, column_offset, limit, column_limit):
    content, _ = file_content(row, file_key, package_hash, base_hash)
    if describe_file(row, file_key, content)['editor'] != 'sheet':
        raise HTTPException(422, '此文件不支持表格预览')
    return sheet_page(content, index, offset, column_offset, limit, column_limit)


def edited_zip(row, body):
    content, files = file_content(row, body.file_key, body.package_hash, body.base_hash)
    editor = describe_file(row, body.file_key, content)['editor']
    try:
        if editor == 'text' and hasattr(body, 'text'):
            changed = save_text(content, body.text, Path(body.file_key).suffix[1:].lower())
        elif editor == 'word' and hasattr(body, 'paragraphs'):
            changed = save_document(content, body.paragraphs)
        elif editor == 'sheet' and hasattr(body, 'cells'):
            changed = save_sheet(content, body.cells)
        else:
            raise HTTPException(422, '此格式不支持在线编辑')
    except ConversationBusinessError as exc:
        raise HTTPException(422, str(exc)) from None
    if len(changed) > MAX_FILE_BYTES:
        raise HTTPException(422, '文件超过在线编辑大小上限')
    files[body.file_key] = changed
    output = BytesIO()
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    data = output.getvalue()
    try:
        read_archive(data)
    except (ValueError, BadZipFile) as exc:
        raise HTTPException(422, str(exc)) from None
    # Package-format failures do not discard edits. Unsafe archives still fail above.
    from .creator_service import inspect_package
    metadata, manifest, _ = inspect_package(data, allow_invalid=True)
    return data, metadata, manifest, describe_file(row, body.file_key, changed)


async def save_file(body, user):
    from .creator_service import owned_package, imported_package_context, package_detail
    await owned_package(body.package_id, user)
    async with in_transaction() as db:
        row = await SkillCreatorPackage.filter(id=body.package_id, owner_user_id=user.id).using_db(db).select_for_update().first()
        if not row:
            raise HTTPException(404, '技能包不存在或无权访问')
        # Freeze legacy receipts before changing the editable package metadata.
        receipt = await imported_package_context(row) if row.imported_skill_id else None
        data, metadata, manifest, detail = await asyncio.to_thread(edited_zip, row, body)
        revision = current_package(row).get('revision', 0) + 1
        key = f'packages/{row.id}/revisions/{uuid.uuid4().hex}/skill.zip'
        digest = await asyncio.to_thread(put_file, key, data)
        saved = {'storage_key': key, 'sha256': digest, 'revision': revision,
                 'manifest': manifest, 'metadata': metadata,
                 'saved_at': datetime.now(timezone.utc).isoformat(), 'saved_by': user.id,
                 'validation': {**(current_package(row)['validation'] or {}),
                                'format_valid': not metadata['format_errors'], 'contract_verified': False,
                                'errors': metadata['format_errors']}}
        row.parsed_metadata = {**row.parsed_metadata, 'saved_package': saved}
        if receipt is not None:
            row.parsed_metadata['imported_context'] = receipt
        if not row.imported_skill_id:
            row.import_batch_id = row.import_item_id = None
        await row.save(using_db=db, update_fields=['parsed_metadata', 'import_batch_id', 'import_item_id'])
        detail['package_hash'] = digest
        return {'file': detail, 'package': await package_detail(row)}
