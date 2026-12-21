"""开发者中心事务入口；正文一版一份，任务只登记版本关联。"""
from datetime import datetime
import hashlib
import unicodedata
from tortoise.transactions import in_transaction
from tortoise.exceptions import IntegrityError
from applications.wrq.agent.models.agent_model import (
    DeveloperSkillClass, Skill, SkillVersion, SkillForm, Source,
    ResourceCategory, SkillResourceBinding, SkillDebugRun, SkillPublication)
from applications.wrq.agent.skill_names import normalized_skill_name
from applications.wrq.catalog import application_options
from applications.wrq.platform_catalog import application_catalog_display
from applications.wrq.auth import user_login_name
from applications.wrq.markdown_storage import write_markdown, read_markdown, discard_markdown
from applications.wrq.sandbox import SandboxResults
from applications.wrq.agent.services.version_service import version_and_form
from applications.wrq.agent.services.published_skill_version import display_skill_version
from applications.wrq.agent.services.knowledge_reference_service import current_knowledge_references
from common.skill_resource_limits import MAX_SKILL_UPLOAD_FILES

STATUS_TEXT = {
    'DRAFT': '草稿',
    'DEBUGGING': '调试中',
    'DEBUG_SUCCESS': '调试成功',
    'DEBUG_FAILED': '调试失败',
    'ONLINE': '已上线',
    'OFFLINE': '已下线',
}

class DeveloperError(ValueError):
    def __init__(self, message, status_code=400, field=None):
        self.status_code, self.field = status_code, field
        super().__init__(message)


def knowledge_ids(values, field='resource_ids'):
    """Resolve integer identity before checking duplicates; names never identify a KB."""
    result = []
    seen = set()
    for value in values:
        text = str(value).strip()
        if isinstance(value, bool) or not isinstance(value, (str, int)) or not text.isascii() or not text.isdecimal():
            raise DeveloperError('知识库编号无效，请重新选择', field=field)
        identifier = int(text)
        if not 1 <= identifier <= 2147483647:
            raise DeveloperError('知识库编号无效，请重新选择', field=field)
        if identifier in seen:
            raise DeveloperError('同一个技能不能重复挂载同一个知识库', field=field)
        seen.add(identifier)
        result.append(identifier)
    return result

def version_text(revision):
    return f'1.0.{revision - 1}'

def next_public_version(value):
    try:
        major, minor, patch = (int(part) for part in str(value).split('.'))
        return f'{major}.{minor}.{patch + 1}'
    except (TypeError, ValueError):
        return '1.0.0'

class DeveloperSkillCrud:
    def __init__(self, sandbox=None):
        self.sandbox = sandbox or SandboxResults()

    @staticmethod
    def debug_status(result):
        """将同事沙箱状态投影为当前版本的持久化技能状态。"""
        if not result:
            return None
        status = str(result.get('status', '')).upper()
        if status in ('QUEUED', 'RUNNING'):
            return 'DEBUGGING'
        if status in ('PASSED', 'COMPLETED', 'SUCCESS', 'SUCCEEDED'):
            return 'DEBUG_SUCCESS'
        if status in ('FAILED', 'FAILURE', 'ERROR', 'TIMEOUT'):
            return 'DEBUG_FAILED'
        return None

    @staticmethod
    def status_value(value):
        """兼容 Tortoise CharEnumField 返回枚举成员或字符串。"""
        return getattr(value, 'value', str(value))

    async def sync_debug_status(self, skill, version, link, result, db=None):
        """只同步当前版本、当前构建的任务，旧任务绝不能覆盖新版本状态。"""
        if (not result or skill.current_version_id != version.id or link.build_id != version.build_id
                or skill.last_debug_run_id != link.run_id
                or self.status_value(skill.display_status) in ('ONLINE', 'OFFLINE')):
            return skill
        target = self.debug_status(result)
        if target and self.status_value(skill.display_status) != target:
            # 轮询返回时可能已经登记新任务、保存新版本或完成上线。
            updated = datetime.now()
            changed = await Skill.filter(
                id=skill.id, current_version_id=version.id, last_debug_run_id=link.run_id,
                display_status=skill.display_status, state=0,
            ).using_db(db).update(display_status=target, updated_time=updated)
            if changed:
                skill.display_status = target
                skill.updated_time = updated
        return skill

    async def metadata(self):
        from .skill_class_service import class_options, stage_options
        categories = await ResourceCategory.filter(is_enabled=True).order_by('id').values('id','code','name')
        return {'skill_classes':await class_options(), 'test_stages':await stage_options(),
                'filter_skill_classes':await class_options(available_only=False),
                'statuses':[{'id':key,'name':name} for key,name in STATUS_TEXT.items()],
                **(await application_catalog_display(include_all=True, loader=application_options)), 'resource_categories':categories,
                'source_types':categories}  # 旧前端响应键兼容；值仍只是用途，不是来源。

    async def get(self, skill_id, user, db=None):
        q = Skill.filter(id=skill_id,create_user_login_name=user_login_name(user),state=0)
        if db:
            q=q.using_db(db).select_for_update()
        skill=await q.first()
        if not skill:
            raise DeveloperError('技能不存在或无权操作',404)
        return skill

    async def name_available(self,name,exclude_id=None,connection=None):
        key=normalized_skill_name(name)
        q=Skill.filter(state=0)
        if exclude_id is not None:
            q=q.exclude(id=exclude_id)
        if connection: q=q.using_db(connection)
        return not any(normalized_skill_name(r.name)==key for r in await q)

    async def validate(self,data,user,db=None,existing_application=None,existing_class_id=None):
        selected_knowledge = knowledge_ids(data.resource_ids)
        knowledge_ids((row.get('id') for row in data.knowledge_bases), 'knowledge_bases')
        for key,message in [('name','技能名称不能为空'),('description','请填写描述'),('instructions','请填写执行指令')]:
            if not getattr(data,key).strip(): raise DeveloperError(message,field=key)
        normalized_skill_name(data.name)
        from .skill_class_service import require_available_class
        await require_available_class(data.class_id, db, published_snapshot=True)
        apps={r['id'] for r in await application_options()}
        application_paso = data.effective_application_paso
        if application_paso and application_paso not in apps and application_paso != existing_application:
            raise DeveloperError('请选择应用目录中存在的应用',field='application_paso')
        if not data.resource_usage.strip():
            raise DeveloperError('请填写资源使用说明',field='resource_usage')
        if len(data.uploaded_resources) > MAX_SKILL_UPLOAD_FILES:
            raise DeveloperError(f'每个技能最多挂载 {MAX_SKILL_UPLOAD_FILES} 个资源文件', field='uploaded_resources')
        files=[]
        for row in data.uploaded_resources:
            file_id = row.get('fileId')
            if isinstance(file_id, bool) or not isinstance(file_id, int):
                raise DeveloperError('上传资源缺少有效文件编号，请重新上传', field='uploaded_resources')
            q = Source.filter(id=file_id, create_user_login_name=user_login_name(user))
            if db: q = q.using_db(db).select_for_update()
            file = await q.first()
            if not file or file.state == 'DELETED':
                raise DeveloperError('上传资源不存在或无访问权限', field='uploaded_resources')
            cq = ResourceCategory.filter(id=file.category_id, is_enabled=True)
            if db: cq = cq.using_db(db).select_for_update()
            category = await cq.first()
            if not category or row.get('category') != category.name:
                raise DeveloperError('请选择并保存资源用途分类', field='uploaded_resources')
            files.append(file)
        keys = []
        for row, file in zip(data.uploaded_resources, files):
            relative = row.get('relativePath')
            if relative:
                from .skill_package_builder import safe_relative_path
                try:
                    safe_relative_path(relative)
                except ValueError as exc:
                    raise DeveloperError(str(exc), field='uploaded_resources') from exc
                if relative.casefold() == 'skill.md':
                    raise DeveloperError('附件不能覆盖SKILL.md', field='uploaded_resources')
            keys.append(unicodedata.normalize('NFKC', relative).casefold() if relative else f'file:{file.id}')
        if len(set(keys)) != len(keys):
            raise DeveloperError('不能重复挂载同一文件', field='uploaded_resources')
        paths = [key for row, key in zip(data.uploaded_resources, keys) if row.get('relativePath')]
        if any(a.startswith(b + '/') or b.startswith(a + '/') for i,a in enumerate(paths) for b in paths[i+1:]):
            raise DeveloperError('附件文件路径与目录冲突', field='uploaded_resources')
        if sum(f.byte_size for f in files) > 50*1024*1024 or any(f.byte_size > 50*1024*1024 for f in files):
            raise DeveloperError('单文件及资源总大小不能超过50MB', field='uploaded_resources')
        knowledge=[]
        if data.resource_ids:
            from tortoise import connections
            connection = db or connections.get('default')
            if connection.capabilities.dialect == 'sqlite':
                query = "SELECT name FROM sqlite_master WHERE type='table' AND name='keenrobot_knowledge_bases'"
            else:
                query = "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='keenrobot_knowledge_bases'"
            tables = await connection.execute_query_dict(query)
            if not tables:
                raise DeveloperError('知识库服务尚未接入，请先使用资源上传', 503, 'resource_ids')
            from applications.knowledge_base.models.knowledge_base_model import KnowledgeBase
            from services.resource_isolation import resolve_isolation_rule
            for kid in selected_knowledge:
                query = KnowledgeBase.filter(resolve_isolation_rule(user),id=kid,state__not=1)
                if db: query = query.using_db(db)
                kb=await query.first()
                if not kb:
                    raise DeveloperError('知识库不存在或无挂载权限',field='resource_ids')
                from applications.wrq.knowledge import document_scope
                await document_scope(user.id, [kid])
                knowledge.append((kid,kb.knowledge_name))
        return files,knowledge

    @staticmethod
    def check_revision(skill,expected):
        if expected!=skill.current_revision:
            raise DeveloperError('技能已被修改或缺少版本信息，请刷新后重试',409)

    async def _write(self,skill,data,user,files,knowledge,db,markdown=None,artifacts=None,extra_update_fields=(),definition_origin="platform",change_source="platform"):
        if change_source not in ('platform', 'local_import', 'skill_creator'):
            raise DeveloperError('技能版本来源无效', 422)
        previous_version_id = skill.current_version_id
        published = await SkillVersion.filter(id=skill.published_version_id).using_db(db).first() if skill.published_version_id else None
        version=await SkillVersion.create(using_db=db,skill_id=skill.id,version=published.version if published else None,
            revision=skill.current_revision,change_source=change_source,create_user_login_name=user_login_name(user),
            update_user_login_name=user_login_name(user))
        technical=data.technical_name or 'skill-'+hashlib.sha256(str(skill.id).encode()).hexdigest()[:24]
        if definition_origin == 'import' and markdown:
            from .skill_definition import sync_definition
            markdown = sync_definition(markdown, data, technical, version=version.version)
        markdown_path = write_markdown(skill.id, markdown) if markdown else ''
        if markdown_path and artifacts is not None: artifacts.append(markdown_path)
        await SkillForm.create(using_db=db,skill_version_id=version.id,name=data.name.strip(),
            skill_class_id=data.class_id,application_paso=data.effective_application_paso,
            description=data.description.strip(),instructions=data.instructions.strip(),
            resource_usage=data.resource_usage or None,compatibility=data.compatibility or None,
            technical_name=technical,skill_markdown_path=markdown_path,definition_origin=definition_origin)
        for index,file in enumerate(files):
            row=data.uploaded_resources[index]
            await SkillResourceBinding.create(using_db=db,skill_id=skill.id,skill_version_id=version.id,
                source_type='upload',source_id=str(file.id),
                file_id=file.id,display_name=(row.get('relativePath') or file.original_name).split('/')[-1],relative_path=row.get('relativePath') or None,
                resource_key=hashlib.sha256(unicodedata.normalize('NFKC', row.get('relativePath') or f'file:{file.id}').casefold().encode()).hexdigest(),
                usage_text=row.get('usage') or row.get('usage_text'),content_hash=file.sha256,sort_order=index)
        for index,(kid,name) in enumerate(knowledge,len(files)):
            await SkillResourceBinding.create(using_db=db,skill_id=skill.id,skill_version_id=version.id,
                source_type='knowledge_base',source_id=kid,resource_key=hashlib.sha256(f'knowledge_base:{kid}'.encode()).hexdigest(),
                display_name=name,usage_text=data.resource_usage or None,sort_order=index)
        skill.name=data.name.strip()
        skill.application_paso=data.effective_application_paso
        skill.skill_classes_id=data.class_id
        skill.update_user_login_name=user_login_name(user)
        skill.current_version_id=version.id
        await skill.save(using_db=db, update_fields=[
            'name', 'application_paso', 'skill_classes_id',
            'update_user_login_name', 'current_version_id', 'updated_time',
            *extra_update_fields,
        ])
        from .knowledge_notification_service import sync_mounts
        await sync_mounts(skill, previous_version_id, db)
        return skill

    async def create(self,user,data):
        if not (data.effective_application_paso or '').strip():
            raise DeveloperError('请选择所属应用', field='application_paso')
        artifacts=[]
        try:
            async with in_transaction() as db:
                await self.lock_name_catalog(db)
                from .knowledge_notification_service import lock_mount_knowledge
                await lock_mount_knowledge(None, knowledge_ids(data.resource_ids), db)
                return await self.create_in_transaction(user,data,db,artifacts=artifacts)
        except BaseException as exc:
            for relative in artifacts: discard_markdown(relative)
            if isinstance(exc, IntegrityError):
                raise DeveloperError('名称或版本发生冲突，请刷新后重试',409) from exc
            raise

    @staticmethod
    async def lock_name_catalog(db):
        # All create/save entry points acquire the same ordered catalog locks before
        # checking names, including requests choosing different skill classes.
        await DeveloperSkillClass.all().using_db(db).select_for_update().order_by('id')

    async def create_in_transaction(self,user,data,db,*,artifacts,definition_origin='platform',change_source='platform'):
        await self.lock_name_catalog(db)
        if not (data.effective_application_paso or '').strip():
            raise DeveloperError('请选择所属应用', field='application_paso')
        files,kbs=await self.validate(data,user,db)
        if not await self.name_available(data.name,connection=db):
            raise DeveloperError('该技能名称已存在，请更换',409,'name')
        skill=await Skill.create(using_db=db,name=data.name.strip(),create_user_login_name=user_login_name(user),
            update_user_login_name=user_login_name(user),skill_classes_id=data.class_id,application_paso=data.effective_application_paso)
        return await self._write(skill,data,user,files,kbs,db,artifacts=artifacts,
            markdown=data.skill_markdown if definition_origin == 'import' else None,definition_origin=definition_origin,change_source=change_source)

    async def save(self,skill_id,user,data,*,definition=False):
        artifacts=[]
        try:
            async with in_transaction() as db:
                return await self.save_in_transaction(skill_id,user,data,db,artifacts=artifacts,definition=definition)
        except BaseException as exc:
            for relative in artifacts: discard_markdown(relative)
            if isinstance(exc, IntegrityError):
                raise DeveloperError('名称或版本发生冲突，请刷新后重试',409) from exc
            raise

    async def save_in_transaction(self,skill_id,user,data,db,*,artifacts,definition=False,import_definition=False,change_source='platform'):
        await self.lock_name_catalog(db)
        from .knowledge_notification_service import lock_mount_knowledge
        await lock_mount_knowledge(skill_id, knowledge_ids(data.resource_ids), db)
        skill=await self.get(skill_id,user,db)
        self.check_revision(skill,data.expected_revision)
        files,kbs=await self.validate(data,user,db,existing_application=skill.application_paso,existing_class_id=skill.skill_classes_id)
        if not await self.name_available(data.name,skill.id,db):
            raise DeveloperError('该技能名称已存在，请更换',409,'name')
        _, previous_form = await version_and_form(skill.current_version_id,db)
        imported = import_definition or previous_form.definition_origin == 'import'
        markdown = (data.skill_markdown or read_markdown(previous_form.skill_markdown_path)) if imported else (data.skill_markdown if definition else None)
        skill.current_revision+=1
        skill.display_status='DRAFT'
        skill.last_debug_run_id=None
        return await self._write(skill,data,user,files,kbs,db,
            markdown=markdown,artifacts=artifacts,definition_origin='import' if imported else 'platform',change_source=change_source,
            extra_update_fields=('current_revision', 'display_status', 'last_debug_run_id'))

    async def delete_draft(self,skill_id,user):
        async with in_transaction() as db:
            await self.lock_name_catalog(db)
            skill=await self.get(skill_id,user,db)
            if skill.display_status not in ('DRAFT', 'OFFLINE'):
                raise DeveloperError('仅草稿或已下线技能可以删除，请先将已上线技能下线')
            skill.state=1
            skill.update_user_login_name=user_login_name(user)
            await skill.save(using_db=db,update_fields=['state','update_user_login_name','updated_time'])

    async def offline(self,skill_id,user,data=None):
        async with in_transaction() as db:
            skill=await self.get(skill_id,user,db)
            if skill.display_status!='ONLINE': raise DeveloperError('只有已上线技能可以下线')
            reason_code = getattr(data, 'reason_code', None) or 'ABILITY_DEFECT'
            reason_text = getattr(data, 'reason_text', None)
            if reason_code == 'OTHER' and not (reason_text or '').strip():
                raise DeveloperError('选择其他下线原因时必须填写具体原因', field='reason_text')
            if reason_code != 'OTHER' and reason_text and reason_text.strip():
                raise DeveloperError('该下线原因不允许填写额外说明', field='reason_text')
            skill.display_status='OFFLINE'; skill.offline_at=datetime.now()
            skill.update_user_login_name=user_login_name(user)
            await skill.save(using_db=db, update_fields=[
                'display_status', 'offline_at', 'update_user_login_name', 'updated_time',
            ])
            published = await SkillVersion.get_or_none(id=skill.published_version_id).using_db(db) if skill.published_version_id else None
            await SkillPublication.create(using_db=db,skill_id=skill.id,skill_version_id=skill.published_version_id or skill.current_version_id,
                version=published.version if published else None, action='OFFLINE',operator_login_name=user_login_name(user),
                reason_code=reason_code, reason_text=(reason_text or '').strip() or None)
            return skill

    @staticmethod
    def expired(result):
        expiry=result.get('expires_at')
        return bool(expiry and expiry<datetime.now(expiry.tzinfo))

    async def latest_debug(self, skill, version, db=None):
        """按登记顺序核对当前构建，只接受最近一次调试的结论。"""
        if not version.build_id or version.skill_id != skill.id or skill.current_version_id != version.id:
            return None, None
        link = await SkillDebugRun.filter(
            skill_id=skill.id, skill_version_id=version.id, create_user_login_name=skill.create_user_login_name,
        ).using_db(db).order_by('-id').first()
        if (not link or link.build_id != version.build_id
                or (skill.last_debug_run_id and skill.last_debug_run_id != link.run_id)):
            return None, None
        return link, await self.sandbox.get(link.run_id, skill.id)

    def debug_passed(self, skill, link, result):
        if not link:
            return False
        if result is not None:
            return self.debug_status(result) == 'DEBUG_SUCCESS'
        # 只有临时记录已清理时，才使用技能表中与本次登记精确对应的通过状态。
        return skill.last_debug_run_id == link.run_id and self.status_value(skill.display_status) == 'DEBUG_SUCCESS'

    async def preserve_debug_outcomes(self, run_ids):
        """弹窗关闭后可能无人轮询，清理前将最新任务的终态同步到技能。"""
        skills = await Skill.filter(state=0, last_debug_run_id__in=run_ids,
                                    display_status__in=['DEBUGGING', 'DEBUG_SUCCESS', 'DEBUG_FAILED'])
        versions = {v.id: v for v in await SkillVersion.filter(id__in=[s.current_version_id for s in skills])}
        for skill in skills:
            version = versions.get(skill.current_version_id)
            if version:
                link, result = await self.latest_debug(skill, version)
                if link and self.debug_status(result) in ('DEBUG_SUCCESS', 'DEBUG_FAILED'):
                    await self.sync_debug_status(skill, version, link, result)

    async def publish(self,skill_id,user):
        async with in_transaction() as db:
            skill=await self.get(skill_id,user,db)
            if skill.display_status=='ONLINE': return skill
            if skill.display_status=='OFFLINE':
                raise DeveloperError('下线技能必须先修改并重新调试通过后才能上线',409)
            version,_=await version_and_form(skill.current_version_id,db)
            if not version or not version.build_id:
                raise DeveloperError('当前版本尚未生成有效构建，不能上线',409)
            link, result = await self.latest_debug(skill, version, db)
            if not self.debug_passed(skill, link, result):
                raise DeveloperError('当前版本最近一次调试尚未通过，请调试成功后再上线',409)
            published = await SkillVersion.get_or_none(id=skill.published_version_id).using_db(db) if skill.published_version_id else None
            version.version = next_public_version(published.version if published else None)
            await version.save(using_db=db, update_fields=['version','updated_time'])
            skill.display_status='ONLINE'; skill.published_at=datetime.now(); skill.published_version_id=version.id
            skill.update_user_login_name=user_login_name(user)
            skill.last_debug_run_id=link.run_id
            await skill.save(using_db=db, update_fields=[
                'display_status', 'published_at', 'published_version_id',
                'update_user_login_name', 'last_debug_run_id', 'updated_time',
            ])
            await SkillPublication.create(using_db=db,skill_id=skill.id,skill_version_id=version.id,
                version=version.version, action='PUBLISH',operator_login_name=user_login_name(user))
            return skill

    async def record_debug_result(self,skill_id,user,data):
        from applications.zhaoyunlong.services.online_debug_run_service import OnlineDebugRunService, OnlineDebugRunNotFoundError
        try:
            await OnlineDebugRunService.get_authorized_run(data.run_id, int(user.id), bool(user.is_superuser))
        except OnlineDebugRunNotFoundError as exc:
            raise DeveloperError('调试任务不存在或无权访问', 404) from exc
        # queued/running即可登记；不相信浏览器传来的成功状态或结果文件。
        result=await self.sandbox.get(data.run_id,skill_id)
        try:
            async with in_transaction() as db:
                skill=await self.get(skill_id,user,db)
                q=SkillVersion.filter(skill_id=skill.id).using_db(db)
                if data.build_id: q=q.filter(build_id=data.build_id)
                if data.skill_version_id: q=q.filter(id=data.skill_version_id)
                version=await q.first() if (data.build_id or data.skill_version_id) else None
                if not version or not version.build_id:
                    raise DeveloperError('调试任务无法对应已保存的构建版本',409)
                old=await SkillDebugRun.filter(run_id=data.run_id).using_db(db).first()
                if old and (old.skill_id!=skill.id or old.skill_version_id!=version.id or old.create_user_login_name!=user_login_name(user)):
                    raise DeveloperError('该任务编号已关联其他技能或版本',409)
                if not old:
                    await SkillDebugRun.create(using_db=db,run_id=data.run_id,skill_id=skill.id,
                        skill_version_id=version.id,build_id=version.build_id,create_user_login_name=user_login_name(user),
                        conversation_input=data.conversation_input,request_document_count=data.request_document_count,
                        resource_manifest_hash=version.manifest_hash)
                if old and (old.build_id != version.build_id or skill.last_debug_run_id != data.run_id):
                    return skill
                if skill.current_version_id==version.id:
                    skill.last_debug_run_id=data.run_id
                    skill.update_user_login_name=user_login_name(user)
                    update_fields = ['last_debug_run_id', 'update_user_login_name', 'updated_time']
                    target = self.debug_status(result) or 'DEBUGGING'
                    if skill.display_status not in ('ONLINE', 'OFFLINE'):
                        skill.display_status = target
                        update_fields.append('display_status')
                    await skill.save(using_db=db, update_fields=update_fields)
                return skill
        except IntegrityError as exc:
            raise DeveloperError('任务登记发生并发冲突，请使用原任务编号重试',409) from exc

    async def debug_link(self,skill_id,run_id,user):
        await self.get(skill_id,user)
        link=await SkillDebugRun.get_or_none(run_id=run_id,skill_id=skill_id,create_user_login_name=user_login_name(user))
        if not link: raise DeveloperError('该任务尚未关联技能版本',404)
        skill=await self.get(skill_id,user)
        version=await SkillVersion.get(id=link.skill_version_id)
        result = await self.sandbox.get(run_id,skill_id)
        await self.sync_debug_status(skill, version, link, result)
        return {'run_id':link.run_id,'skill_id':skill_id,'skill_version_id':version.id,
                'version':version.version,'build_id':link.build_id,
                'is_current_version':skill.current_version_id==version.id,
                'is_latest':skill.last_debug_run_id in (None, link.run_id),
                'result_expired':self.debug_passed(skill, link, result) and (result is None or self.expired(result)),
                'task':result}

    async def list(self,user,*,page=None,page_size=None,name='',class_id=None,status=None,application=''):
        query=Skill.filter(create_user_login_name=user_login_name(user),state=0).order_by('-updated_time','-id')
        if name.strip():
            query=query.filter(name__icontains=name.strip())
        if class_id is not None:
            query=query.filter(skill_classes_id=class_id)
        if application.strip():
            query=query.filter(application_paso__in=[application.strip(), '*'])
        if status:
            status=self.status_value(status)
            # Refresh only running jobs that can enter the requested debug status,
            # before counting/paging. A conditional write protects newer skill versions.
            if status in {'DEBUGGING','DEBUG_SUCCESS','DEBUG_FAILED'}:
                running=await query.filter(display_status='DEBUGGING')
                versions={v.id:v for v in await SkillVersion.filter(id__in=[s.current_version_id for s in running])}
                for skill in running:
                    version=versions.get(skill.current_version_id)
                    if not version:
                        continue
                    try:
                        link, result = await self.latest_debug(skill, version)
                    except Exception as exc:
                        from configure import LOGGER
                        LOGGER.warning('筛选时查询调试状态暂不可用: {}',type(exc).__name__)
                        continue
                    if link:
                        await self.sync_debug_status(skill, version, link, result)
            query=query.filter(display_status=status)
        if page is None or page_size is None:
            return await query
        total=await query.count()
        return await query.offset((page-1)*page_size).limit(page_size), total

    async def output(self,skill,user,knowledge_update_count=None,*,include_markdown:bool=True):
        if knowledge_update_count is None:
            from .knowledge_notification_service import counts
            knowledge_update_count = (await counts(user, [skill.id])).get(skill.id, 0)
        version,form=await version_and_form(skill.current_version_id)
        if not version or not form or version.skill_id!=skill.id:
            raise DeveloperError('技能缺少有效版本或表单，请检查迁移记录',409)
        categories={r.id:r.name for r in await ResourceCategory.all()}
        files=[]
        bindings = await SkillResourceBinding.filter(skill_version_id=version.id).order_by('sort_order','id')
        knowledge = await current_knowledge_references(bindings)
        for binding in bindings:
            if binding.file_id is not None:
                file=await Source.get_or_none(id=binding.file_id)
                if not file: raise DeveloperError('挂载文件不存在，请核对资源关系',409)
                category=categories.get(file.category_id,'')
                files.append({'id':f'binding:{binding.id}' if binding.relative_path else f'file:{file.id}','fileId':file.id,'relativePath':binding.relative_path,
                    'name':binding.display_name or file.original_name,'size':file.byte_size,'lastModified':0,'category':category,'savedCategory':category,
                    'downloadUrl':f'/skills/developer/download-resource-file?file_id={file.id}',
                    'usage':binding.usage_text or ''})
        link, result = await self.latest_debug(skill, version)
        debug=None
        passed = self.debug_passed(skill, link, result)
        if link and (result or passed):
            await self.sync_debug_status(skill, version, link, result)
            debug={'id':link.run_id,'runId':link.run_id,'buildId':link.build_id,'skillVersionId':version.id,
                'status':('passed' if passed else str(result.get('status','')).lower()),
                'resultExpired':passed and (result is None or self.expired(result)),
                'output':'调试通过' if passed else result.get('error_message') or '调试状态来自沙箱服务。',
                'origin':'backend'}
        page_status = STATUS_TEXT.get(self.status_value(skill.display_status), '草稿')
        if page_status not in ('已上线','已下线') and debug:
            page_status = {'passed':'调试成功','failed':'调试失败','queued':'调试中','running':'调试中'}.get(debug['status'], page_status)
        return {'id':skill.id,'name':form.name,'class_id':form.skill_class_id,
            'knowledge_update_count':knowledge_update_count,
            'application_paso':form.application_paso,'application_ids':[form.application_paso] if form.application_paso else [],'description':form.description,
            'instructions':form.instructions,'resource_ids':[k['id'] for k in knowledge],
            'resource_usage':form.resource_usage or '','compatibility':form.compatibility or '',
            'definition_origin':form.definition_origin,'technical_name':form.technical_name,'uploaded_resources':files,'knowledge_bases':knowledge,
            'skill_markdown':display_skill_version(read_markdown(form.skill_markdown_path), version.version,
                allow_missing_metadata=form.definition_origin == "import",
                omit_resource_notes=form.definition_origin == "import") if include_markdown and form.skill_markdown_path else '',
            'version':version.version,'current_revision':version.revision,
            'skill_version_id':version.id,'status':page_status,'creator_login_name':skill.create_user_login_name,'updater_login_name':skill.update_user_login_name,
            'creator_name':user.alias or user.username,'updated_at':skill.updated_time,'backend_skill_id':skill.id,
            'build_id':version.build_id,'build_origin':'backend' if version.build_id else None,'debug':debug}
