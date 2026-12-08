"""Publication history integration tests: SQLite and temporary archives only."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import zipfile

import httpx
from fastapi import FastAPI
from tortoise import Tortoise

from configure import PROJECT_CONFIG
from applications.wrq.auth import AuthControl
from applications.wrq.agent.models.agent_model import (
    DeveloperSkillClass, Skill, SkillVersion, SkillForm, SkillPublication, SkillDebugRun,
)
from applications.wrq.agent.services.developer_skill_crud import DeveloperError, DeveloperSkillCrud
from applications.wrq.agent.services.skill_update_history import list_update_history, package_file_count
from applications.wrq.migrations.backfill_skill_package_counts import backfill


class HistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models': [
            'applications.wrq.agent.models.agent_model', 'applications.user.models.user_model',
        ]}, use_tz=False, timezone='Asia/Shanghai')
        await Tortoise.generate_schemas()
        self.temp = tempfile.TemporaryDirectory(prefix='skill-history-')
        self.root = Path(self.temp.name)
        self.config = patch.object(PROJECT_CONFIG, 'SKILL_BUILD_DIR', str(self.root))
        self.config.start()
        self.owner = SimpleNamespace(username='owner', id=1, is_superuser=False)
        self.viewer = SimpleNamespace(username='viewer', id=2, is_superuser=False)
        self.klass = await DeveloperSkillClass.create(name='测试设计', publication_status='PUBLISHED', published_revision=1)
        self.skill = await Skill.create(name='技能', create_user_login_name='owner', skill_classes_id=self.klass.id)

    async def asyncTearDown(self):
        self.config.stop()
        self.temp.cleanup()
        await Tortoise.close_connections()

    async def revision(self, number, *, release=None, source=None, origin='import', files=None):
        version = await SkillVersion.create(skill_id=self.skill.id, revision=number, version=release,
            change_source=source, package_file_count=files, create_user_login_name='owner')
        await SkillForm.create(skill_version_id=version.id, name=f'发布名称{number}', skill_class_id=self.klass.id,
            description='描述', instructions='指令', definition_origin=origin)
        await Skill.filter(id=self.skill.id).update(current_revision=number, current_version_id=version.id)
        if release:
            publication = await SkillPublication.create(skill_id=self.skill.id, skill_version_id=version.id,
                version=release, action='PUBLISH', operator_login_name='owner')
            await SkillPublication.filter(id=publication.id).update(created_time=datetime(2026, 12, 1) + timedelta(minutes=number))
            await Skill.filter(id=self.skill.id).update(published_version_id=version.id, display_status='ONLINE')
        return version

    async def test_never_published_empty_for_owner_and_private_for_other_user(self):
        await self.revision(1, source='platform', origin='platform')
        result = await list_update_history(self.skill.id, self.owner)
        self.assertEqual(result['items'], [])
        self.assertIsNone(result['latest_published_version'])
        with self.assertRaises(DeveloperError) as error:
            await list_update_history(self.skill.id, self.viewer)
        self.assertEqual(error.exception.status_code, 404)

    async def test_draft_debug_and_offline_preserve_public_releases_and_published_header(self):
        version = await self.revision(1, release='1.0.0', source='local_import', files=3)
        await self.revision(2, source='platform', origin='platform')
        await Skill.filter(id=self.skill.id).update(name='未上线的秘密名称')
        await SkillPublication.create(skill_id=self.skill.id, skill_version_id=version.id,
            action='OFFLINE', version='1.0.0', operator_login_name='owner')
        for state in ('DRAFT', 'DEBUGGING', 'DEBUG_FAILED', 'DEBUG_SUCCESS', 'OFFLINE'):
            await Skill.filter(id=self.skill.id).update(display_status=state)
            result = await list_update_history(self.skill.id, self.viewer)
            self.assertEqual(result['total'], 1)
            self.assertEqual(result['name'], '发布名称1')
            self.assertEqual(result['latest_published_version'], '1.0.0')
            self.assertEqual(result['items'][0]['event_type'], 'publish')
            self.assertEqual(result['items'][0]['file_count'], 3)
            self.assertNotIn('storage', str(result))
        with self.assertRaises(DeveloperError):
            await DeveloperSkillCrud().get(self.skill.id, self.viewer)

    async def test_sources_and_arrows_ignore_unpublished_revision_and_paginate(self):
        await self.revision(1, release='1.0.0', origin='platform')
        await self.revision(2, source='platform')
        await self.revision(3, release='1.0.1', source='local_import', files=4)
        await self.revision(4, release='1.0.2', source='skill_creator', files=5)
        await self.revision(5, release='1.0.3', source='platform', files=6)
        one = await list_update_history(self.skill.id, self.viewer, page_size=2)
        self.assertEqual(one['total'], 4)
        self.assertEqual([row['event_type'] for row in one['items']], ['version_update', 'import_update'])
        self.assertEqual(one['items'][0]['from_version'], '1.0.2')
        self.assertEqual(one['items'][1]['from_version'], '1.0.1')
        self.assertEqual(one['items'][1]['source_label'], 'Skill Creator 生成导入')
        two = await list_update_history(self.skill.id, self.viewer, page=2, page_size=2)
        self.assertEqual(two['name'], '发布名称5')
        self.assertEqual(two['latest_published_version'], '1.0.3')
        self.assertEqual(two['items'][0]['from_version'], '1.0.0')
        self.assertEqual(two['items'][1]['event_type'], 'publish')
        self.assertIsNone(two['items'][1]['from_version'])

    async def test_legacy_import_display_does_not_rewrite_database_source(self):
        old = await self.revision(1, release='1.0.0', origin='import')
        await self.revision(2, release='1.0.1', origin='import')
        result = await list_update_history(self.skill.id, self.viewer)
        self.assertEqual(result['items'][0]['source_label'], '本地导入')
        self.assertIsNone(result['items'][0]['file_count'])
        await old.refresh_from_db()
        self.assertIsNone(old.change_source)

    async def test_missing_historical_form_does_not_leak_current_draft(self):
        old = await self.revision(1, release='1.0.0')
        await SkillForm.filter(skill_version_id=old.id).delete()
        await self.revision(2)
        result = await list_update_history(self.skill.id, self.viewer)
        self.assertEqual(result['name'], '技能')
        self.assertEqual(result['items'][0]['source_label'], '来源未记录')

    async def test_equal_timestamps_use_id_order_across_page_boundary(self):
        await self.revision(1, release='1.0.0')
        await self.revision(2, release='1.0.1')
        await SkillPublication.all().update(created_time=datetime(2026, 12, 1))
        result = await list_update_history(self.skill.id, self.viewer, page_size=1)
        self.assertEqual(result['items'][0]['to_version'], '1.0.1')
        self.assertEqual(result['items'][0]['from_version'], '1.0.0')

    async def test_deleted_skill_not_public(self):
        await self.revision(1, release='1.0.0')
        await Skill.filter(id=self.skill.id).update(state=1)
        with self.assertRaises(DeveloperError):
            await list_update_history(self.skill.id, self.viewer)

    async def ready_to_publish(self):
        version = await self.revision(1, source='platform', origin='platform', files=2)
        await SkillVersion.filter(id=version.id).update(build_id='fixed-build')
        await SkillDebugRun.create(run_id='debug-success', skill_id=self.skill.id, skill_version_id=version.id,
            build_id='fixed-build', create_user_login_name='owner')
        return DeveloperSkillCrud(sandbox=SimpleNamespace(get=AsyncMock(return_value={'status': 'PASSED'})))

    async def test_publish_appends_once_and_repeated_call_is_idempotent(self):
        crud = await self.ready_to_publish()
        await crud.publish(self.skill.id, self.owner)
        await crud.publish(self.skill.id, self.owner)
        result = await list_update_history(self.skill.id, self.viewer)
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['items'][0]['to_version'], '1.0.0')

    async def test_failed_publication_rolls_back_version_and_history(self):
        crud = await self.ready_to_publish()
        with patch.object(SkillPublication, 'create', AsyncMock(side_effect=RuntimeError('write failure'))):
            with self.assertRaises(RuntimeError):
                await crud.publish(self.skill.id, self.owner)
        await self.skill.refresh_from_db()
        self.assertIsNone(self.skill.published_version_id)
        self.assertEqual(await SkillPublication.all().count(), 0)
        version = await SkillVersion.get(id=self.skill.current_version_id)
        self.assertIsNone(version.version)

    async def test_http_auth_query_validation_and_no_store(self):
        from applications.wrq.agent.views.skill_catalog_view import skill_catalog
        app = FastAPI()
        app.include_router(skill_catalog, prefix='/skills')
        await self.revision(1, release='1.0.0')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://local') as client:
            path = '/skills/catalog/list-update-history'
            self.assertEqual((await client.get(path, params={'skill_id': self.skill.id})).status_code, 401)
            app.dependency_overrides[AuthControl.is_authed] = lambda: self.viewer
            response = await client.get(path, params={'skill_id': self.skill.id, 'page_size': 1})
            self.assertEqual(response.status_code, 200)
            self.assertIn('no-store', response.headers['cache-control'])
            self.assertEqual(response.json()['data']['total'], 1)
            self.assertEqual((await client.get(path, params={'skill_id': 0})).status_code, 422)
            self.assertEqual((await client.get(path, params={'skill_id': self.skill.id, 'page_size': 51})).status_code, 422)

    async def test_count_and_backfill_use_published_zip_only_and_preserve_metadata(self):
        archive = self.root / 'package.zip'
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('skill/', '')
            package.writestr('skill/SKILL.md', '# Skill')
            package.writestr('skill/scripts/a.py', 'pass')
            package.writestr('skill/references/info.md', 'info')
        self.assertEqual(package_file_count(archive, self.root), 3)
        released = await self.revision(1, release='1.0.0')
        await SkillVersion.filter(id=released.id).update(package_storage_key=str(archive), build_id='old-build')
        await released.refresh_from_db()
        timestamp = released.updated_time
        draft = await self.revision(2)
        await SkillVersion.filter(id=draft.id).update(package_storage_key=str(archive))
        missing = await self.revision(3, release='1.0.1')
        preview = await backfill(apply=False)
        self.assertEqual(preview['updated'], 0)
        await released.refresh_from_db()
        self.assertIsNone(released.package_file_count)
        result = await backfill(apply=True)
        self.assertEqual(result['updated'], 1)
        self.assertEqual(result['skipped'], 1)
        await released.refresh_from_db()
        self.assertEqual(released.package_file_count, 3)
        self.assertEqual(released.updated_time, timestamp)
        self.assertIsNone(released.change_source)
        await draft.refresh_from_db()
        await missing.refresh_from_db()
        self.assertIsNone(draft.package_file_count)
        self.assertIsNone(missing.package_file_count)
        self.assertEqual((await backfill(apply=True))['updated'], 0)

    async def test_count_rejects_outside_root_and_invalid_zip(self):
        with self.assertRaises(ValueError):
            package_file_count(self.root.parent / 'outside.zip', self.root)
        invalid = self.root / 'invalid.zip'
        invalid.write_bytes(b'not a zip')
        with self.assertRaises(zipfile.BadZipFile):
            package_file_count(invalid, self.root)


if __name__ == '__main__':
    unittest.main()
