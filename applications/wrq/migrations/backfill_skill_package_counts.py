"""Backfill retained publication ZIP counts; preview by default, --apply persists."""
import argparse
import asyncio
import json
import sys
import zipfile

from tortoise import Tortoise
from tortoise.expressions import Subquery

from applications.wrq.agent.models.agent_model import SkillPublication, SkillVersion
from applications.wrq.agent.services.skill_update_history import package_file_count
from applications.wrq.database import wrq_connections
from configure import PROJECT_CONFIG


async def backfill(*, apply=False, skill_id=None):
    events = SkillPublication.filter(action='PUBLISH')
    if skill_id is not None:
        events = events.filter(skill_id=skill_id)
    query = SkillVersion.filter(id__in=Subquery(events.values('skill_version_id')), package_file_count__isnull=True)
    totals = {'checked': 0, 'updated': 0, 'skipped': 0}
    cursor = 0
    while rows := await query.filter(id__gt=cursor).order_by('id').limit(100):
        for row in rows:
            cursor = row.id
            totals['checked'] += 1
            try:
                if not row.package_storage_key:
                    raise ValueError('没有保留历史技能包位置')
                count = await asyncio.to_thread(package_file_count, row.package_storage_key, PROJECT_CONFIG.SKILL_BUILD_DIR)
            except (OSError, ValueError, zipfile.BadZipFile):
                totals['skipped'] += 1
                print(json.dumps({'version_id': row.id, 'skipped': '历史包缺失、不可读或不在构建目录内'}, ensure_ascii=False))
                continue
            if apply:
                # Only fill missing metrics for the same build; preserve metadata timestamps.
                totals['updated'] += await SkillVersion.filter(id=row.id, build_id=row.build_id,
                    package_storage_key=row.package_storage_key, package_file_count__isnull=True).update(package_file_count=count)
            print(json.dumps({'version_id': row.id, 'file_count': count, 'apply': apply}, ensure_ascii=False))
    print(json.dumps(totals, ensure_ascii=False))
    return totals


async def main(args):
    await Tortoise.init(config={
        'connections': wrq_connections(PROJECT_CONFIG.DATABASE_CONNECTIONS),
        'apps': {'models': {'models': PROJECT_CONFIG.APPLICATIONS_MODELS, 'default_connection': 'default'}},
        'use_tz': False, 'timezone': 'Asia/Shanghai',
    })
    try:
        await backfill(apply=args.apply, skill_id=args.skill_id)
    finally:
        await Tortoise.close_connections()


if __name__ == '__main__':
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--skill-id', type=int)
    asyncio.run(main(parser.parse_args()))
