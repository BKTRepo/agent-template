"""Read-only publication timeline; drafts and offline events never become releases."""
import zipfile
from pathlib import Path

from applications.wrq.auth import user_login_name
from applications.wrq.agent.models.agent_model import (
    DeveloperSkillClass, Skill, SkillForm, SkillPublication, SkillVersion,
)
from .developer_skill_crud import DeveloperError


def package_file_count(path, root):
    """Count actual ZIP file entries, including SKILL.md and nested files."""
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(Path(root).resolve()):
        raise ValueError('技能包不在构建目录内')
    with zipfile.ZipFile(resolved) as package:
        return sum(not item.is_dir() for item in package.infolist())


def version_source(version, form):
    source = version.change_source if version else None
    labels = {'platform': '手动修改', 'local_import': '本地导入', 'skill_creator': 'Skill Creator 生成导入'}
    if source in labels:
        return source, labels[source]
    if form and form.definition_origin == 'import':
        # Product-approved legacy display; do not backfill a guessed database source.
        return 'local_import', '本地导入'
    if form and form.definition_origin == 'platform':
        return 'platform', '平台创建/修改'
    return None, '来源未记录'


async def list_update_history(skill_id, user, *, page=1, page_size=20):
    page, page_size = max(1, page), max(1, min(page_size, 50))
    skill = await Skill.get_or_none(id=skill_id, state=0)
    if not skill:
        raise DeveloperError('技能不存在', 404)
    query = SkillPublication.filter(skill_id=skill.id, action='PUBLISH')
    total = await query.count()
    # A previously released skill remains publicly readable while its new revision
    # is a private draft. Never disclose another user's unpublished form by ID.
    if not total and not (getattr(user, 'is_superuser', False) or
                          skill.create_user_login_name == user_login_name(user)):
        raise DeveloperError('技能不存在或尚未发布', 404)
    ordered = query.order_by('-created_time', '-id')
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    offset = (page - 1) * page_size
    rows = await ordered.offset(offset).limit(page_size + 1)
    latest = rows[0] if page == 1 and rows else await ordered.first()
    ids = {row.skill_version_id for row in rows}
    if latest:
        ids.add(latest.skill_version_id)
    elif skill.current_version_id:
        ids.add(skill.current_version_id)
    versions = {row.id: row for row in await SkillVersion.filter(id__in=list(ids), skill_id=skill.id)}
    forms = {row.skill_version_id: row for row in await SkillForm.filter(skill_version_id__in=list(versions))}
    header = forms.get(latest.skill_version_id if latest else skill.current_version_id)
    klass = await DeveloperSkillClass.get_or_none(id=header.skill_class_id) if header else None
    class_name = ((klass.published_content or {}).get('name') or klass.name) if klass else ''
    items = []
    for index, row in enumerate(rows[:page_size]):
        version, form = versions.get(row.skill_version_id), forms.get(row.skill_version_id)
        source, label = version_source(version, form)
        previous = rows[index + 1] if index + 1 < len(rows) else None
        first = offset + index == total - 1
        event = 'publish' if first else ('import_update' if source in ('local_import', 'skill_creator') else 'version_update')
        items.append({
            'publication_id': row.id, 'event_type': event,
            'from_version': previous.version if previous else None, 'to_version': row.version,
            'published_at': row.created_time, 'source': source, 'source_label': label,
            'file_count': version.package_file_count if version else None,
        })
    return {
        'skill_id': skill.id, 'name': header.name if header else ('技能' if total else skill.name),
        'class_name': class_name, 'latest_published_version': latest.version if latest else None,
        'items': items, 'total': total, 'page': page, 'page_size': page_size, 'pages': pages,
    }
