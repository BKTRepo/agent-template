"""Explicit full replacement, bound to an owned skill and immutable base revision."""
from tortoise.transactions import in_transaction
from tortoise.timezone import now
from applications.wrq.agent.models.agent_model import SkillImportBatch, SkillImportItem, SkillForm, SkillVersion
from applications.wrq.auth import user_login_name
from applications.wrq.agent.schemas.skill_import_schema import ImportSelection
from .developer_skill_crud import DeveloperSkillCrud, DeveloperError
from .skill_import_service import SkillImportService


class SkillUpdateImportService:
    def __init__(self, importer=None):
        self.importer = importer or SkillImportService()
        self.crud = DeveloperSkillCrud()

    async def prepare(self, uploads, manifest, skill_id, revision, user):
        if manifest.replaces_import_id:
            raise DeveloperError('覆盖更新不能引用其他导入批次', 422)
        skill = await self.crud.get(skill_id, user)
        self.crud.check_revision(skill, revision)
        if self.crud.status_value(skill.display_status) == 'DEBUGGING':
            raise DeveloperError('技能正在调试，请结束调试后再覆盖更新', 409)
        form = await SkillForm.get(skill_version_id=skill.current_version_id)
        batch = await self.importer.prepare(uploads, manifest, user)
        if len(batch['items']) != 1 or not batch['items'][0]['valid']:
            await self.importer.discard(batch['import_id'], user)
            raise DeveloperError('覆盖更新必须上传且仅上传一个完整技能，包含有效的SKILL.md和全部资源', 422)
        row = await SkillImportItem.get(id=batch['items'][0]['item_id'])
        target = {'skill_id': skill.id, 'revision': revision, 'name': form.name,
                  'class_id': form.skill_class_id, 'application_paso': form.application_paso}
        async with in_transaction() as db:
            current = await self.crud.get(skill_id, user, db)
            self.crud.check_revision(current, revision)
            row.skill_id = skill_id
            row.payload = {**row.payload, 'operation': 'full_update', 'replace_content': True,
                           'update_target': target}
            row.selection = ImportSelection(item_id=row.id, name=target['name'], class_id=target['class_id'],
                application_paso=target['application_paso'], expected_revision=revision).model_dump()
            await row.save(using_db=db, update_fields=['skill_id', 'payload', 'selection'])
        version = await SkillVersion.get(id=skill.current_version_id)
        files = [{'path': 'SKILL.md', 'size': (self.importer.directory(batch['import_id']) / row.payload['markdown_storage']).stat().st_size}]
        files.extend({'path': f['relative_path'], 'size': f['size']} for f in row.payload['attachments'])
        return {'update_token': batch['import_id'], 'target': target, 'version': version.version,
                'expires_at': batch['expires_at'], 'files': files, 'warnings': row.payload.get('warnings', [])}

    async def confirm(self, body, user):
        batch = await SkillImportBatch.get_or_none(id=body.update_token, owner_login=user_login_name(user))
        if not batch:
            raise DeveloperError('更新候选不存在或无权访问', 404)
        rows = await self.importer._rows(batch.id, user)
        if len(rows) != 1 or rows[0].payload.get('operation') != 'full_update':
            raise DeveloperError('该候选不是覆盖更新，请重新上传', 409)
        row = rows[0]
        target = row.payload['update_target']
        if target['skill_id'] != body.target_skill_id or target['revision'] != body.expected_revision:
            raise DeveloperError('更新目标或修订号与准备记录不一致', 409)
        await self.crud.get(body.target_skill_id, user)  # Recheck ownership even for successful retries.
        if row.payload.get('client_request_id') not in (None, body.client_request_id):
            raise DeveloperError('该候选已被另一请求使用，请刷新结果', 409)
        if row.status != 'SUCCEEDED' and batch.expires_at < now():
            raise DeveloperError('更新候选已过期，请重新上传', 410)
        await self.importer.import_one(batch.id, ImportSelection(**row.selection), user,
            full_update=True, client_request_id=body.client_request_id)
        await row.refresh_from_db()
        if row.status != 'SUCCEEDED':
            raise DeveloperError('；'.join(row.errors) or '覆盖更新失败，原内容保持不变', 409)
        version = await SkillVersion.get(id=row.payload['applied_version_id'])
        return {'skill_id': target['skill_id'], 'revision': row.payload['applied_revision'],
                'skill_version_id': version.id, 'version': version.version, 'status': 'DRAFT',
                'version_changes_on_publish': True, 'import_id': batch.id}
