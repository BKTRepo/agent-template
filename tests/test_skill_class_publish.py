import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from tortoise import Tortoise

from applications.wrq.agent.models.agent_model import DeveloperSkillClass, TestStage, Skill, SkillVersion, SkillForm
from applications.wrq.agent.schemas.skill_class_schema import SkillClassCreate, SkillClassUpdate, SkillClassRemove
from applications.wrq.agent.services.skill_class_service import SkillClassService, require_available_class
from applications.wrq.agent.services.skill_catalog_service import SkillCatalogService
from applications.wrq.agent.services.developer_skill_crud import DeveloperError, DeveloperSkillCrud
from applications.wrq.agent.views.skill_class_view import skill_classes
from applications.wrq.auth import AuthControl


class SkillClassPublishTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models': [
            'applications.wrq.agent.models.agent_model', 'applications.user.models.user_model']})
        await Tortoise.generate_schemas()
        await TestStage.create(id=1, code='planning', name='测试规划')
        await TestStage.create(id=2, code='design', name='测试设计')
        self.service = SkillClassService()
        self.owner = SimpleNamespace(username='qa1', id=1, alias='QA')
        self.other = SimpleNamespace(username='qa2', id=2, alias='Other', is_superuser=True)
        self.form = dict(name='发布测试', test_stage_id=1, description='说明', input_description='需求',
                         output_description='测试要点列表', template='# 模板\n保持原文')

    async def asyncTearDown(self):
        await Tortoise.close_connections()

    async def create(self, **changes):
        return await self.service.create(SkillClassCreate(**{**self.form, **changes}), self.owner)

    async def publish(self, row, user=None):
        return await self.service.publish(SkillClassRemove(class_id=row['id'], expected_revision=row['revision']), user or self.owner)

    async def test_draft_owner_visible_but_not_selectable_or_referenceable(self):
        row = await self.create()
        self.assertEqual(row['publication_status'], 'DRAFT')
        self.assertTrue(row['can_edit']); self.assertTrue(row['can_publish'])
        self.assertFalse(row['can_create_implementation'])
        with self.assertRaises(DeveloperError) as denied:
            await self.service.detail(row['id'], self.other)
        self.assertEqual(denied.exception.status_code,404)
        self.assertEqual((await self.service.list(self.other))['total'], 0)
        self.assertEqual((await self.service.metadata())['skill_classes'], [])
        with self.assertRaisesRegex(DeveloperError, '尚未发布'):
            await require_available_class(row['id'])
        with self.assertRaisesRegex(DeveloperError, '尚未发布'):
            await SkillCatalogService().class_detail(row['id'])
        with self.assertRaisesRegex(DeveloperError, '尚未发布'):
            await SkillCatalogService().list(class_id=row['id'])

    async def test_output_required_at_publish_and_only_owner_may_publish(self):
        row = await self.create()
        await DeveloperSkillClass.filter(id=row['id']).update(output_description='')
        with self.assertRaises(DeveloperError) as denied:
            await self.publish(row, self.other)
        self.assertEqual(denied.exception.status_code, 403)
        with self.assertRaisesRegex(DeveloperError, '输出描述'):
            await self.publish(row)
        stored = await DeveloperSkillClass.get(id=row['id'])
        self.assertEqual(stored.revision, 1)
        self.assertEqual(stored.publication_status, 'DRAFT')

    async def test_published_contract_remains_until_republish(self):
        row = await self.publish(await self.create())
        self.assertTrue(row['can_create_implementation'])
        self.assertFalse(row['can_publish'])
        self.assertEqual(row['revision'], row['published_revision'])
        edited = await self.service.update(SkillClassUpdate(**{**self.form, 'name': '新的草稿名称', 'test_stage_id': 2},
            class_id=row['id'], expected_revision=row['revision']), self.owner)
        self.assertTrue(edited['has_unpublished_changes'])
        self.assertTrue(edited['can_publish'])
        self.assertEqual(edited['publication_status'], 'DRAFT')
        self.assertTrue(edited['can_create_implementation'])
        self.assertEqual((await DeveloperSkillClass.get(id=row['id'])).publication_status, 'DRAFT')
        self.assertEqual((await self.service.metadata())['skill_classes'][0]['name'], self.form['name'])
        self.assertEqual((await require_available_class(row['id'])).id, row['id'])
        public = (await SkillCatalogService().class_detail(row['id']))
        self.assertEqual(public['name'], self.form['name'])
        self.assertEqual(public['test_stage_id'], 1)
        self.assertEqual((await SkillCatalogService().class_detail(row['id']))['template'], self.form['template'])
        with patch('applications.wrq.agent.services.developer_service_v2.application_options', AsyncMock(return_value=[])):
            metadata = await DeveloperSkillCrud().metadata()
        self.assertEqual(metadata['skill_classes'][0]['name'], self.form['name'])
        self.assertEqual(metadata['filter_skill_classes'][0]['name'], self.form['name'])
        self.assertEqual(metadata['filter_skill_classes'][0]['test_stage_id'], 1)
        with self.assertRaisesRegex(DeveloperError, '刷新'):
            await self.publish(row)
        published = await self.publish(edited)
        self.assertEqual(published['publication_status'], 'PUBLISHED')
        self.assertTrue(published['can_create_implementation'])
        self.assertFalse(published['has_unpublished_changes'])
        public = (await self.service.metadata())['skill_classes'][0]
        self.assertEqual(public['name'], '新的草稿名称')
        self.assertEqual(public['test_stage_id'], 2)
        with patch('applications.wrq.agent.services.developer_service_v2.application_options', AsyncMock(return_value=[])):
            metadata = await DeveloperSkillCrud().metadata()
        self.assertEqual(metadata['filter_skill_classes'][0]['name'], '新的草稿名称')
        self.assertEqual(metadata['filter_skill_classes'][0]['test_stage_id'], 2)

    async def test_publish_checks_enabled_stage_and_keeps_old_contract_on_failure(self):
        row = await self.publish(await self.create())
        edited = await self.service.update(SkillClassUpdate(**{**self.form, 'description': '新说明'},
            class_id=row['id'], expected_revision=row['revision']), self.owner)
        await DeveloperSkillClass.filter(id=row['id']).update(output_description='')
        with self.assertRaisesRegex(DeveloperError, '输出描述'):
            await self.publish(edited)
        self.assertEqual((await SkillCatalogService().class_detail(row['id']))['output_description'], self.form['output_description'])
        await DeveloperSkillClass.filter(id=row['id']).update(is_enabled=False)
        with self.assertRaisesRegex(DeveloperError, '停用'):
            await self.publish(edited)

    async def test_http_create_edit_publish_and_duplicate_submission(self):
        app = FastAPI(); app.include_router(skill_classes, prefix='/skills')
        app.dependency_overrides[AuthControl.is_authed] = lambda: self.owner
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            for value in [None, '', '   ']:
                invalid = {**self.form, 'output_description': value}
                if value is None:
                    invalid.pop('output_description')
                self.assertEqual((await client.post('/skills/classes/create', json=invalid)).status_code, 422)
            row = (await client.post('/skills/classes/create', json=self.form)).json()['data']
            await DeveloperSkillClass.filter(id=row['id']).update(output_description='')
            body = {'class_id': row['id'], 'expected_revision': row['revision']}
            self.assertEqual((await client.post('/skills/classes/publish', json=body)).status_code, 400)
            row = (await client.post('/skills/classes/update', json={**self.form, **body})).json()['data']
            body['expected_revision'] = row['revision']
            response = await client.post('/skills/classes/publish', json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['data']['publication_status'], 'PUBLISHED')
            self.assertEqual((await client.post('/skills/classes/publish', json=body)).status_code, 409)
            options = (await client.get('/skills/classes/get-metadata')).json()['data']['skill_classes']
            self.assertEqual(options[0]['id'], row['id'])

    async def test_published_snapshot_stage_and_name_filter_use_live_contract(self):
        row = await self.publish(await self.create())
        await self.service.update(SkillClassUpdate(**{**self.form, 'test_stage_id': 2, 'name': '未生效的改名'},
            class_id=row['id'], expected_revision=row['revision']), self.owner)
        from applications.wrq.agent.services.skill_class_service import class_options
        with patch('applications.wrq.agent.services.skill_catalog_service.application_options', AsyncMock(return_value=[])):
            options = await SkillCatalogService().metadata()
        self.assertEqual(options['skill_classes'][0]['test_stage_id'], 1)
        self.assertEqual((await class_options())[0]['name'], self.form['name'])
        self.assertEqual((await class_options(available_only=False))[0]['name'], self.form['name'])

    async def test_legacy_pending_publication_is_managed_as_draft_but_old_release_remains_usable(self):
        row = await self.publish(await self.create())
        await DeveloperSkillClass.filter(id=row['id']).update(revision=row['revision'] + 1)
        pending = await self.service.detail(row['id'], self.owner)
        self.assertEqual(pending['publication_status'], 'DRAFT')
        self.assertTrue(pending['can_publish'])
        self.assertTrue(pending['can_create_implementation'])
        self.assertEqual((await self.service.metadata())['skill_classes'][0]['name'], self.form['name'])
        self.assertEqual((await require_available_class(row['id'])).id, row['id'])
        self.assertEqual((await SkillCatalogService().class_detail(row['id']))['name'], self.form['name'])

    async def test_editing_legacy_published_class_preserves_existing_online_skill(self):
        row = await self.create()
        await DeveloperSkillClass.filter(id=row['id']).update(publication_status='PUBLISHED')
        skill = await Skill.create(name='已上线技能', create_user_login_name='qa1',
                                   skill_classes_id=row['id'], display_status='ONLINE')
        version = await SkillVersion.create(skill_id=skill.id, revision=1, create_user_login_name='qa1', build_id='fixed-release')
        await SkillForm.create(skill_version_id=version.id, skill_class_id=row['id'], name=skill.name,
                               technical_name='fixed-skill', description='说明', instructions='固定发布正文')
        skill.current_version_id = skill.published_version_id = version.id
        await skill.save()
        edited = await self.service.update(SkillClassUpdate(**{**self.form, 'description': '尚未发布的新说明'},
            class_id=row['id'], expected_revision=row['revision']), self.owner)
        self.assertEqual(edited['publication_status'], 'DRAFT')
        self.assertTrue(edited['can_create_implementation'])
        self.assertEqual((await require_available_class(row['id'])).id, row['id'])
        _, release, content = await SkillCatalogService().published(skill.id, online=True)
        self.assertEqual(release.build_id, 'fixed-release')
        self.assertEqual(content.instructions, '固定发布正文')
        self.assertEqual((await SkillCatalogService().class_detail(row['id']))['description'], self.form['description'])

    async def test_live_name_reserved_until_republish_and_duplicate_publish_blocked(self):
        row = await self.publish(await self.create())
        with self.assertRaisesRegex(DeveloperError, '没有待发布修改'):
            await self.publish(row)
        edited = await self.service.update(SkillClassUpdate(**{**self.form, 'name': '新名称'},
            class_id=row['id'], expected_revision=row['revision']), self.owner)
        with self.assertRaisesRegex(DeveloperError, '同名'):
            await self.create()
        await self.publish(edited)
        self.assertEqual((await self.create())['publication_status'], 'DRAFT')

    async def test_legacy_public_contract_frozen_on_first_edit(self):
        row = await self.create()
        await DeveloperSkillClass.filter(id=row['id']).update(publication_status='PUBLISHED', published_revision=1)
        edited = await self.service.update(SkillClassUpdate(**{**self.form, 'description': '新的待发布描述'},
            class_id=row['id'], expected_revision=1), self.owner)
        self.assertEqual((await SkillCatalogService().class_detail(row['id']))['description'], self.form['description'])
        await self.publish(edited)
        self.assertEqual((await SkillCatalogService().class_detail(row['id']))['description'], '新的待发布描述')

    async def test_unchanged_save_preserves_all_columns_in_each_publication_state(self):
        for state in ('draft', 'published', 'pending', 'legacy'):
            with self.subTest(state=state):
                row = await self.create(name=f'无修改{state}')
                if state in ('published', 'pending'):
                    row = await self.publish(row)
                if state == 'pending':
                    row = await self.service.update(SkillClassUpdate(**{**self.form, 'name': row['name'], 'description': '待发布修改'},
                        class_id=row['id'], expected_revision=row['revision']), self.owner)
                if state == 'legacy':
                    await DeveloperSkillClass.filter(id=row['id']).update(publication_status='PUBLISHED', published_revision=row['revision'])
                stored = await DeveloperSkillClass.get(id=row['id'])
                before = await DeveloperSkillClass.filter(id=row['id']).values()
                values = {key: getattr(stored, key) for key in self.form}
                values.update(name=' '+stored.name+' ', description='\n'+stored.description+'\n', template=stored.template.replace('\n', '\r\n'))
                saved = await self.service.update(SkillClassUpdate(**values,
                    class_id=row['id'], expected_revision=stored.revision), self.owner)
                self.assertFalse(saved['changed'])
                self.assertEqual(before, await DeveloperSkillClass.filter(id=row['id']).values())

    async def test_real_edit_changes_once_and_noop_still_checks_identity_and_revision(self):
        row = await self.publish(await self.create())
        data = SkillClassUpdate(**{**self.form, 'template': self.form['template']+' '},
            class_id=row['id'], expected_revision=row['revision'])
        saved = await self.service.update(data, self.owner)
        self.assertTrue(saved['changed'])
        self.assertEqual(saved['revision'], row['revision']+1)
        self.assertTrue(saved['has_unpublished_changes'])
        with self.assertRaisesRegex(DeveloperError, '刷新'):
            await self.service.update(data, self.owner)
        data = data.model_copy(update={'expected_revision': saved['revision']})
        with self.assertRaises(DeveloperError) as denied:
            await self.service.update(data, self.other)
        self.assertEqual(denied.exception.status_code, 403)
        self.assertFalse((await self.service.update(data, self.owner))['changed'])

    async def test_http_unchanged_update_returns_original_revision_and_publication(self):
        row = await self.publish(await self.create())
        app = FastAPI(); app.include_router(skill_classes, prefix='/skills')
        app.dependency_overrides[AuthControl.is_authed] = lambda: self.owner
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/skills/classes/update', json={**self.form,
                'class_id': row['id'], 'expected_revision': row['revision']})
            self.assertEqual(response.status_code, 200)
            saved = response.json()['data']
            self.assertFalse(saved['changed'])
            self.assertEqual(saved['revision'], row['revision'])
            self.assertFalse(saved['can_publish'])
            self.assertFalse(saved['has_unpublished_changes'])
