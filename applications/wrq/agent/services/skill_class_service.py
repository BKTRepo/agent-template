"""大类保存草稿、本人发布后可用；字典、所有权、修订号及删除保护共用一个事务入口。"""
import hashlib
import unicodedata
from collections import defaultdict

from tortoise.exceptions import IntegrityError
from tortoise.expressions import Q
from tortoise.timezone import now
from tortoise.transactions import in_transaction

from applications.user.models.user_model import User
from applications.wrq.auth import user_login_name
from applications.wrq.agent.models.agent_model import DeveloperSkillClass, TestStage, Skill, SkillForm, SkillVersion
from .developer_skill_crud import DeveloperError, DeveloperSkillCrud, STATUS_TEXT


def normalize_class_name(value):
    return unicodedata.normalize('NFKC', value).strip().casefold()


def class_name_key(value):
    return hashlib.sha256(normalize_class_name(value).encode('utf-8')).hexdigest()


def comparable_class_content(values):
    # textarea 使用 LF；模板保留缩进及空格，普通描述沿用请求模型的首尾去空白规则。
    result = {'test_stage_id': values['test_stage_id']}
    for key in ('name', 'description', 'input_description', 'output_description', 'template'):
        value = (values[key] or '').replace('\r\n', '\n').replace('\r', '\n')
        result[key] = value if key == 'template' else value.strip()
    return result


def available_classes():
    # 已发布过的大类在编辑草稿期间仍可使用，业务选项始终投影已发布快照。
    return DeveloperSkillClass.filter(state=0, is_enabled=True).filter(
        Q(publication_status='PUBLISHED') | Q(published_revision__isnull=False))


def has_published_class(row):
    return row.publication_status == 'PUBLISHED' or row.published_revision is not None


def current_class_published(row):
    return row.publication_status == 'PUBLISHED' and (row.published_revision is None or row.published_revision == row.revision)


async def require_available_class(class_id, db=None, *, published_snapshot=True):
    query = DeveloperSkillClass.filter(state=0, id=class_id)
    if db is not None:
        query = query.using_db(db).select_for_update()
    row = await query.first()
    if not row:
        raise DeveloperError('技能大类不存在、已删除或已停用，请重新选择', 409, 'class_id')
    if not current_class_published(row) and not (published_snapshot and row.published_revision is not None):
        raise DeveloperError('该技能大类尚未发布', 409, 'class_id')
    if not row.is_enabled:
        raise DeveloperError('技能大类已停用，请重新选择', 409, 'class_id')
    return row


def published_content(row):
    fields = ('name', 'description', 'test_stage_id', 'input_description', 'output_description', 'template', 'input_schema', 'output_schema')
    # 旧预置大类没有快照，保留数据库直接补填历史字段的兼容性。
    return row.published_content if row.published_content is not None else {key: getattr(row, key) for key in fields}


async def stage_options():
    return await TestStage.filter(is_enabled=True).order_by('sort_order', 'id').values('id', 'code', 'name', 'description')


def class_option(row, stages, *, published=False):
    data = published_content(row) if published else {key: getattr(row, key) for key in ('name', 'description', 'test_stage_id')}
    stage = stages.get(data['test_stage_id'])
    return {'id': row.id, 'name': data['name'], 'is_enabled': row.is_enabled,
            'description': data['description'] or '', 'test_stage_id': data['test_stage_id'],
            'test_stage_name': stage.name if stage else None, 'test_stage_code': stage.code if stage else None}


async def class_options(*, available_only=True):
    stages = {row.id: row for row in await TestStage.all()}
    query = available_classes() if available_only else DeveloperSkillClass.filter(state=0).filter(
        Q(publication_status='PUBLISHED') | Q(published_revision__isnull=False))
    return [class_option(row, stages, published=True) for row in await query.order_by('id')]


async def implementation_status_counts(class_ids=None, db=None):
    """Count distinct active implementations, including their currently published class."""
    query = Skill.filter(state=0)
    if db is not None:
        query = query.using_db(db)
    skills = await query.values('id', 'skill_classes_id', 'current_version_id', 'published_version_id', 'display_status')
    version_ids = {row[field] for row in skills for field in ('current_version_id', 'published_version_id') if row[field]}
    forms = SkillForm.filter(skill_version_id__in=version_ids)
    if db is not None:
        forms = forms.using_db(db)
    versions = {row['skill_version_id']: row['skill_class_id'] for row in await forms.values('skill_version_id', 'skill_class_id')}
    grouped = defaultdict(lambda: defaultdict(set))
    wanted = set(class_ids) if class_ids is not None else None
    for skill in skills:
        for class_id in {skill['skill_classes_id'], versions.get(skill['current_version_id']), versions.get(skill['published_version_id'])}:
            if class_id is not None and (wanted is None or class_id in wanted):
                status = getattr(skill['display_status'], 'value', skill['display_status'])
                grouped[class_id][status].add(skill['id'])
    return {key: {status: len(ids) for status, ids in states.items()} for key, states in grouped.items()}


async def implementation_counts(class_ids=None, db=None):
    return {key: sum(states.values()) for key, states in (await implementation_status_counts(class_ids, db)).items()}


def implementation_delete_reason(states):
    total = sum(states.values())
    if not total:
        return None
    labels = {'ONLINE': '已上线实现', **{key: value for key, value in STATUS_TEXT.items() if key != 'ONLINE'}}
    details = '、'.join(f'{name} {states[status]} 个' for status, name in labels.items() if states.get(status))
    return f'该大类下仍有未清理的技能：{details}。请先清理后再删除该大类。'


async def online_implementation_counts(class_ids):
    """Only online published definitions contribute to the displayed count."""
    skills = await Skill.filter(state=0, display_status='ONLINE').exclude(published_version_id=None).values('id', 'published_version_id')
    versions = {row.id: row for row in await SkillVersion.filter(id__in=[skill['published_version_id'] for skill in skills])}
    forms = {row.skill_version_id: row for row in await SkillForm.filter(skill_version_id__in=list(versions), skill_class_id__in=class_ids)}
    counts = defaultdict(int)
    for skill in skills:
        version = versions.get(skill['published_version_id'])
        form = forms.get(skill['published_version_id'])
        if version and version.skill_id == skill['id'] and form:
            counts[form.skill_class_id] += 1
    return counts


class SkillClassService:
    async def metadata(self):
        return {'test_stages': await stage_options(), 'skill_classes': await class_options()}

    async def _present(self, rows, user):
        status_counts = await implementation_status_counts([row.id for row in rows])
        online_counts = await online_implementation_counts([row.id for row in rows])
        stages = {row.id: row for row in await TestStage.all()}
        logins = {row.create_user_login_name for row in rows if row.create_user_login_name}
        users = await User.filter(username__in=logins)
        names = {row.username: row.alias or row.username for row in users}
        login = user_login_name(user) if user is not None else None
        result = []
        for row in rows:
            mine = bool(login and row.create_user_login_name == login)
            states = status_counts.get(row.id, {})
            count = sum(states.values())
            public_view = not mine and has_published_class(row)
            content = published_content(row) if public_view else {key: getattr(row, key) for key in ('input_description', 'output_description', 'input_schema', 'output_schema', 'template')}
            result.append({**class_option(row, stages, published=public_view), 'class_code': f'class-{row.id}',
                'input_description': content.get('input_description') or '', 'output_description': content.get('output_description') or '',
                'input_schema': content.get('input_schema'), 'output_schema': content.get('output_schema'), 'template': content.get('template') or '',
                'creator_login_name': row.create_user_login_name,
                'maintainer_name': names.get(row.create_user_login_name, row.create_user_login_name or '未填写'),
                'created_time': row.created_time, 'updated_time': row.published_at if public_view else row.updated_time, 'revision': (row.published_revision or row.revision) if public_view else row.revision,
                'publication_status': 'PUBLISHED' if public_view or current_class_published(row) else 'DRAFT', 'published_revision': row.published_revision, 'published_at': row.published_at,
                'has_unpublished_changes': mine and row.published_revision is not None and row.published_revision != row.revision,
                'can_publish': mine and row.is_enabled and row.published_revision != row.revision,
                'can_create_implementation': (current_class_published(row) or row.published_revision is not None) and row.is_enabled,
                'implementation_count': online_counts.get(row.id, 0), 'dependent_skill_count': count,
                'is_mine': mine, 'can_edit': mine, 'can_delete': mine and count == 0,
                'delete_disabled_reason': implementation_delete_reason(states)})
        return result

    async def detail(self, class_id, user=None):
        row = await DeveloperSkillClass.get_or_none(id=class_id, state=0)
        mine = bool(row and user is not None and row.create_user_login_name == user_login_name(user))
        if not row or (not mine and not has_published_class(row)):
            raise DeveloperError('技能大类不存在或已删除', 404)
        return (await self._present([row], user))[0]

    async def list(self, user, *, test_stage_id=None, page=1, page_size=10):
        all_rows = await DeveloperSkillClass.filter(state=0).order_by('-updated_time', '-id')
        all_stages = await stage_options()
        login = user_login_name(user)
        counts = defaultdict(int)
        visible = []
        published_total = 0
        for row in all_rows:
            released = has_published_class(row)
            if released:
                published_total += 1
                counts[published_content(row).get('test_stage_id')] += 1
            mine = bool(login and row.create_user_login_name == login)
            if not mine and not released:
                continue
            stage_id = row.test_stage_id if mine else published_content(row).get('test_stage_id')
            if test_stage_id is None or stage_id == test_stage_id:
                visible.append(row)
        total = len(visible)
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        items = visible[(page - 1) * page_size:page * page_size]
        return {'items': await self._present(items, user), 'total': total, 'page': page, 'page_size': page_size,
                'pages': pages, 'summary': {'total': published_total, 'covered_stages': sum(bool(counts[s['id']]) for s in all_stages),
                    'unassigned': counts[None], 'stages': [{**stage, 'count': counts[stage['id']]} for stage in all_stages]}}

    @staticmethod
    async def _validate(data, db, exclude_id=None):
        if not await TestStage.filter(id=data.test_stage_id, is_enabled=True).using_db(db).select_for_update().first():
            raise DeveloperError('请选择有效的测试阶段', 400, 'test_stage_id')
        rows = DeveloperSkillClass.filter(state=0)
        if exclude_id is not None:
            rows = rows.exclude(id=exclude_id)
        # Also covers legacy fixtures/data whose normalized key is not populated yet.
        if any(normalize_class_name(row.name) == normalize_class_name(data.name) or
               ((row.publication_status == 'PUBLISHED' or row.published_revision is not None) and normalize_class_name(published_content(row)['name']) == normalize_class_name(data.name))
               for row in await rows.using_db(db)):
            raise DeveloperError('已存在同名大类，请换一个名称', 409, 'name')

    @staticmethod
    async def _owned(class_id, user, expected_revision, db):
        row = await DeveloperSkillClass.filter(id=class_id, state=0).using_db(db).select_for_update().first()
        if not row:
            raise DeveloperError('技能大类不存在或已删除', 404)
        if row.create_user_login_name != user_login_name(user):
            raise DeveloperError('仅维护人可修改该大类', 403)
        if row.revision != expected_revision:
            raise DeveloperError('大类已被修改，请刷新后重试', 409)
        return row

    async def create(self, data, user):
        try:
            async with in_transaction() as db:
                await DeveloperSkillCrud.lock_name_catalog(db)
                await self._validate(data, db)
                row = await DeveloperSkillClass.create(using_db=db, **data.model_dump(),
                    active_name_key=class_name_key(data.name), create_user_login_name=user_login_name(user),
                    update_user_login_name=user_login_name(user))
        except IntegrityError as exc:
            raise DeveloperError('已存在同名大类，请换一个名称', 409, 'name') from exc
        return await self.detail(row.id, user)

    async def update(self, data, user):
        try:
            async with in_transaction() as db:
                await DeveloperSkillCrud.lock_name_catalog(db)
                row = await self._owned(data.class_id, user, data.expected_revision, db)
                values = data.model_dump(exclude={'class_id', 'expected_revision'})
                changed = comparable_class_content(values) != comparable_class_content({key: getattr(row, key) for key in values})
                if changed:
                    await self._validate(data, db, row.id)
                    if row.publication_status == 'PUBLISHED' and row.published_content is None:
                        row.published_content = published_content(row)
                    if row.publication_status == 'PUBLISHED' and row.published_revision is None:
                        row.published_revision = row.revision
                    for key, value in values.items():
                        setattr(row, key, value)
                    row.active_name_key = class_name_key(data.name)
                    row.update_user_login_name = user_login_name(user)
                    row.revision += 1
                    row.publication_status = 'DRAFT'
                    await row.save(using_db=db)
        except IntegrityError as exc:
            raise DeveloperError('已存在同名大类，请换一个名称', 409, 'name') from exc
        return {**await self.detail(row.id, user), 'changed': changed}

    async def publish(self, data, user):
        async with in_transaction() as db:
            await DeveloperSkillCrud.lock_name_catalog(db)
            row = await self._owned(data.class_id, user, data.expected_revision, db)
            if row.publication_status == 'PUBLISHED' and row.published_revision == row.revision:
                raise DeveloperError('该大类已发布且没有待发布修改', 409)
            if not row.is_enabled:
                raise DeveloperError('技能大类已停用，不能发布', 409)
            if not (row.output_description or '').strip():
                raise DeveloperError('发布前请补全输出描述', 400, 'output_description')
            from ..schemas.skill_class_schema import SkillClassCreate
            from pydantic import ValidationError
            fields = ('name', 'description', 'test_stage_id', 'input_description', 'output_description', 'template')
            try:
                form = SkillClassCreate.model_validate({key: getattr(row, key) for key in fields})
            except ValidationError as exc:
                raise DeveloperError('发布前请补全大类名称、测试阶段、功能说明、输入描述及Skill模板', 400) from exc
            await self._validate(form, db, row.id)
            row.revision += 1
            row.publication_status = 'PUBLISHED'
            row.published_revision = row.revision
            row.published_content = {**form.model_dump(), 'input_schema': row.input_schema, 'output_schema': row.output_schema}
            row.published_at = now()
            row.update_user_login_name = user_login_name(user)
            await row.save(using_db=db)
        return await self.detail(row.id, user)

    async def remove(self, data, user):
        async with in_transaction() as db:
            # Same lock order as create/save/import; no implementation can enter
            # between this reference check and the logical deletion.
            await DeveloperSkillCrud.lock_name_catalog(db)
            row = await self._owned(data.class_id, user, data.expected_revision, db)
            reason = implementation_delete_reason((await implementation_status_counts([row.id], db)).get(row.id, {}))
            if reason:
                raise DeveloperError(reason, 409)
            row.state, row.active_name_key, row.deleted_time = 1, None, now()
            row.revision += 1
            row.update_user_login_name = user_login_name(user)
            await row.save(using_db=db)
        return {'removed': True, 'class_id': row.id, 'name': row.name}
