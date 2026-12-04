import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError
from tortoise import Tortoise

from applications.wrq.agent.models.agent_model import DeveloperSkillClass, TestStage, Skill, SkillVersion, SkillForm
from applications.wrq.agent.schemas.skill_class_schema import SkillClassCreate, SkillClassUpdate, SkillClassRemove
from applications.wrq.agent.services.skill_class_service import SkillClassService, implementation_counts, require_available_class
from applications.wrq.agent.services.developer_skill_crud import DeveloperError, DeveloperSkillCrud
from applications.wrq.agent.services.skill_catalog_service import SkillCatalogService


class SkillClassTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models':[
            'applications.wrq.agent.models.agent_model', 'applications.user.models.user_model']})
        await Tortoise.generate_schemas()
        await TestStage.create(id=1, code='planning', name='测试规划', sort_order=1)
        await TestStage.create(id=2, code='design', name='测试设计', sort_order=2)
        self.user=SimpleNamespace(username='u1',alias='User 1',id=1)
        self.other=SimpleNamespace(username='u2',alias='User 2',id=2)
        self.service=SkillClassService()

    async def asyncTearDown(self):
        await Tortoise.close_connections()

    def data(self, name='新大类', stage=1):
        return SkillClassCreate(name=name,test_stage_id=stage,description='功能说明',input_description='需求文档',output_description='测试产出',template='# Steps\nDo work')

    async def create(self, name='新大类', stage=1):
        row=await self.service.create(self.data(name,stage),self.user)
        await DeveloperSkillClass.filter(id=row['id']).update(publication_status='PUBLISHED',published_revision=1)
        return await self.service.detail(row['id'],self.user)

    async def implementation(self, class_id, status='DRAFT', published_class_id=None):
        skill=await Skill.create(name='impl',skill_classes_id=class_id,create_user_login_name='u1',display_status=status)
        version=await SkillVersion.create(skill_id=skill.id,revision=1,create_user_login_name='u1',build_id=f'b-{skill.id}')
        await SkillForm.create(skill_version_id=version.id,name='impl',skill_class_id=published_class_id or class_id,
            description='desc',instructions='steps',technical_name='test')
        skill.current_version_id=version.id
        if status=='ONLINE' or published_class_id: skill.published_version_id=version.id
        await skill.save()
        return skill

    async def test_published_class_available_and_owner_is_server_identity(self):
        row=await self.create()
        self.assertTrue(row['can_edit']);self.assertTrue(row['can_delete'])
        self.assertEqual(row['creator_login_name'],'u1')
        self.assertEqual(row['test_stage_name'],'测试规划')
        self.assertEqual((await self.service.metadata())['skill_classes'][0]['id'],row['id'])
        self.assertFalse((await self.service.detail(row['id'],self.other))['can_edit'])
        await require_available_class(row['id'])

    async def test_normalized_duplicate_and_form_boundaries(self):
        await self.create('ＡＢＣ')
        with self.assertRaisesRegex(DeveloperError,'同名大类'): await self.create('abc')
        for values in [{'name':'x'*21},{'description':' '},{'input_description':'x'*201},
                       {'output_description':'x'*201},{'template':''},{'test_stage_id':0},
                       {'create_user_login_name':'other'},{'test_stage_id':'1'}]:
            with self.subTest(values=values),self.assertRaises(ValidationError):
                SkillClassCreate.model_validate({**self.data().model_dump(),**values})

    async def test_update_checks_owner_revision_and_keeps_schema(self):
        row=await self.create()
        await DeveloperSkillClass.filter(id=row['id']).update(input_schema={'type':'object'},output_schema={'type':'array'})
        update=SkillClassUpdate(**self.data('Edited',2).model_dump(),class_id=row['id'],expected_revision=1)
        with self.assertRaises(DeveloperError) as denied: await self.service.update(update,self.other)
        self.assertEqual(denied.exception.status_code,403)
        saved=await self.service.update(update,self.user)
        self.assertEqual(saved['revision'],2);self.assertEqual(saved['id'],row['id'])
        self.assertEqual(saved['test_stage_id'],2);self.assertEqual(saved['input_schema'],{'type':'object'})
        with self.assertRaisesRegex(DeveloperError,'刷新'):await self.service.update(update,self.user)

    async def test_remove_owner_check_logical_delete_and_recreate_name(self):
        row=await self.create()
        request=SkillClassRemove(class_id=row['id'],expected_revision=1)
        with self.assertRaises(DeveloperError) as denied:await self.service.remove(request,self.other)
        self.assertEqual(denied.exception.status_code,403)
        await self.service.remove(request,self.user)
        self.assertEqual((await self.service.metadata())['skill_classes'],[])
        with self.assertRaises(DeveloperError):await require_available_class(row['id'])
        with self.assertRaises(DeveloperError):await self.service.detail(row['id'],self.user)
        self.assertEqual((await DeveloperSkillClass.get(id=row['id'])).state,1)
        self.assertNotEqual((await self.create())['id'],row['id'])

    async def test_all_active_implementation_states_protect_deletion(self):
        for status in ['DRAFT','DEBUGGING','DEBUG_SUCCESS','DEBUG_FAILED','ONLINE','OFFLINE']:
            row=await self.create(status)
            await self.implementation(row['id'],status)
            detail=await self.service.detail(row['id'],self.user)
            self.assertEqual(detail['implementation_count'],1 if status == 'ONLINE' else 0)
            self.assertEqual(detail['dependent_skill_count'], 1)
            self.assertFalse(detail['can_delete'])
            with self.assertRaisesRegex(DeveloperError,'仍有未清理的技能'):
                await self.service.remove(SkillClassRemove(class_id=row['id'],expected_revision=1),self.user)

    async def test_published_reference_protects_old_class_and_count_is_distinct(self):
        old=await self.create('Old');new=await self.create('New')
        skill=await self.implementation(new['id'],'ONLINE',old['id'])
        self.assertEqual(await implementation_counts(),{old['id']:1,new['id']:1})
        with self.assertRaisesRegex(DeveloperError,'仍有未清理的技能'):
            await self.service.remove(SkillClassRemove(class_id=old['id'],expected_revision=1),self.user)
        skill.skill_classes_id=old['id'];await skill.save()
        self.assertEqual((await implementation_counts())[old['id']],1)
        skill.state=1;await skill.save()
        await self.service.remove(SkillClassRemove(class_id=old['id'],expected_revision=1),self.user)

    async def test_display_count_tracks_online_lifecycle_and_deduplicates_versions(self):
        row = await self.create()
        skill = await self.implementation(row['id'])
        async def displayed():
            return (await self.service.detail(row['id'], self.user))['implementation_count']
        self.assertEqual(await displayed(), 0)
        skill.published_version_id = skill.current_version_id
        skill.display_status = 'ONLINE'
        await skill.save()
        self.assertEqual(await displayed(), 1)
        version = await SkillVersion.create(skill_id=skill.id, revision=2, create_user_login_name='u1')
        await SkillForm.create(skill_version_id=version.id, name='edited', skill_class_id=row['id'],
            description='desc', instructions='steps', technical_name='edited')
        skill.current_version_id = version.id
        await skill.save()
        self.assertEqual(await displayed(), 1)
        skill.display_status = 'OFFLINE'
        await skill.save()
        self.assertEqual(await displayed(), 0)
        self.assertFalse((await self.service.detail(row['id'], self.user))['can_delete'])
        skill.display_status = 'ONLINE'
        await skill.save()
        self.assertEqual(await displayed(), 1)
        skill.state = 1
        await skill.save()
        self.assertEqual(await displayed(), 0)
        self.assertTrue((await self.service.detail(row['id'], self.user))['can_delete'])

    async def test_display_count_uses_published_class_while_both_references_block_deletion(self):
        old = await self.create('Published')
        draft = await self.create('Draft class')
        skill = await self.implementation(draft['id'], 'ONLINE', old['id'])
        for row, expected in [(old, 1), (draft, 0)]:
            detail = await self.service.detail(row['id'], self.user)
            self.assertEqual(detail['implementation_count'], expected)
            self.assertFalse(detail['can_delete'])
            self.assertEqual(detail['delete_disabled_reason'], '该大类下仍有未清理的技能：已上线实现 1 个。请先清理后再删除该大类。')
        version = await SkillVersion.create(skill_id=skill.id, revision=2, create_user_login_name='u1')
        await SkillForm.create(skill_version_id=version.id, name='new draft', skill_class_id=draft['id'],
            description='desc', instructions='steps', technical_name='new-draft')
        skill.current_version_id = version.id
        await skill.save()
        self.assertEqual((await self.service.detail(old['id'], self.user))['implementation_count'], 1)
        self.assertEqual((await self.service.detail(draft['id'], self.user))['implementation_count'], 0)

    async def test_invalid_online_publication_is_not_counted(self):
        row = await self.create()
        skill = await self.implementation(row['id'], 'ONLINE')
        other = await self.implementation(row['id'], 'DRAFT')
        skill.published_version_id = other.current_version_id
        await skill.save()
        self.assertEqual((await self.service.detail(row['id'], self.user))['implementation_count'], 0)
        skill.published_version_id = skill.current_version_id
        await skill.save()
        await SkillForm.filter(skill_version_id=skill.published_version_id).delete()
        self.assertEqual((await self.service.detail(row['id'], self.user))['implementation_count'], 0)

    async def test_stage_rail_counts_and_filtered_pagination(self):
        for i in range(3):await self.create(f'规划{i}',1)
        await self.create('设计',2)
        page=await self.service.list(self.user,test_stage_id=1,page_size=2,page=2)
        self.assertEqual((page['total'],page['pages'],len(page['items'])),(3,2,1))
        self.assertEqual(page['summary']['total'],4)
        self.assertEqual([row['count'] for row in page['summary']['stages']],[3,1])
        self.assertEqual(page['summary']['covered_stages'],2)

    async def test_disabled_stage_and_legacy_readonly_catalog(self):
        await TestStage.filter(id=2).update(is_enabled=False)
        with self.assertRaisesRegex(DeveloperError,'测试阶段'):await self.create('Disabled',2)
        legacy=await DeveloperSkillClass.create(name='Legacy',input_schema={'type':'object'},publication_status='PUBLISHED')
        row=await self.service.detail(legacy.id,self.user)
        self.assertFalse(row['can_edit']);self.assertFalse(row['can_delete'])
        self.assertIsNone(row['creator_login_name']);self.assertIsNone(row['test_stage_id'])
        self.assertEqual(row['maintainer_name'],'未填写')
        self.assertEqual(row['input_schema'],{'type':'object'})

    async def test_catalog_stage_filter_uses_published_form_before_count(self):
        one=await self.create('Planning',1);two=await self.create('Design',2)
        await self.implementation(one['id'],'ONLINE')
        await self.implementation(two['id'],'ONLINE')
        await self.implementation(two['id'],'OFFLINE')
        with patch.object(SkillCatalogService,'chat_call_counts',AsyncMock(return_value={})):
            page=await SkillCatalogService().list(test_stage_id=2,page_size=1)
            self.assertEqual(page['total'],1);self.assertEqual(page['items'][0]['class_id'],two['id'])
            mismatch=await SkillCatalogService().list(test_stage_id=1,class_id=two['id'])
            self.assertEqual(mismatch['total'],0)

    async def test_http_routes_and_untrusted_owner_rejected(self):
        import httpx
        from fastapi import FastAPI
        from applications.wrq.auth import AuthControl
        from applications.wrq.agent.views.skill_class_view import skill_classes
        app=FastAPI();app.include_router(skill_classes,prefix='/skills')
        app.dependency_overrides[AuthControl.is_authed]=lambda:self.user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            response=await client.post('/skills/classes/create',json=self.data().model_dump())
            self.assertEqual(response.status_code,200,response.text)
            row=response.json()['data']
            self.assertTrue(row['can_edit'])
            self.assertEqual((await client.get('/skills/classes/list',params={'test_stage_id':1})).json()['data']['total'],1)
            bad=await client.post('/skills/classes/create',json={**self.data('bad').model_dump(),'create_user_login_name':'u2'})
            self.assertNotEqual(bad.status_code,200)
            removed=await client.post('/skills/classes/remove',json={'class_id':row['id'],'expected_revision':row['revision']})
            self.assertTrue(removed.json()['data']['removed'])


    async def test_http_full_lifecycle_two_identities_and_reference_guard(self):
        import httpx
        from fastapi import FastAPI
        from applications.wrq.auth import AuthControl
        from applications.wrq.agent.views.skill_class_view import skill_classes
        app=FastAPI();app.include_router(skill_classes,prefix='/skills')
        identity=[self.user]
        app.dependency_overrides[AuthControl.is_authed]=lambda:identity[0]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            created=await client.post('/skills/classes/create',json=self.data('全流程大类').model_dump())
            self.assertEqual(created.status_code,200,created.text)
            row=created.json()['data'];class_id=row['id']
            identity[0]=self.other
            viewed=await client.get('/skills/classes/get',params={'class_id':class_id})
            self.assertEqual(viewed.status_code,404)
            self.assertEqual((await client.get('/skills/classes/list')).json()['data']['total'],0)
            body={**self.data('越权改名').model_dump(),'class_id':class_id,'expected_revision':1}
            self.assertEqual((await client.post('/skills/classes/update',json=body)).status_code,403)
            self.assertEqual((await client.post('/skills/classes/remove',json={'class_id':class_id,'expected_revision':1})).status_code,403)
            identity[0]=self.user
            body.update(name='修改后大类',test_stage_id=2)
            updated=await client.post('/skills/classes/update',json=body)
            self.assertEqual(updated.status_code,200,updated.text)
            self.assertEqual(updated.json()['data']['id'],class_id)
            self.assertEqual(updated.json()['data']['revision'],2)
            self.assertEqual(await DeveloperSkillClass.filter(state=0).count(),1)
            self.assertEqual((await client.post('/skills/classes/update',json=body)).status_code,409)
            self.assertEqual((await client.get('/skills/classes/list',params={'test_stage_id':1})).json()['data']['total'],0)
            self.assertEqual((await client.get('/skills/classes/list',params={'test_stage_id':2})).json()['data']['total'],1)
            await DeveloperSkillClass.filter(id=class_id).update(publication_status='PUBLISHED',published_revision=2)
            impl=await self.implementation(class_id,'OFFLINE')
            remove={'class_id':class_id,'expected_revision':2}
            self.assertEqual((await client.post('/skills/classes/remove',json=remove)).status_code,409)
            impl.state=1;await impl.save()
            self.assertEqual((await client.post('/skills/classes/remove',json=remove)).status_code,200)
            self.assertEqual((await client.get('/skills/classes/get',params={'class_id':class_id})).status_code,404)
            self.assertEqual((await client.get('/skills/classes/get-metadata')).json()['data']['skill_classes'],[])

    async def test_exact_character_limits_and_template_original_text(self):
        template='  # 模板\n\n    保持缩进\n[资料](templates/中文.md)\n'
        data=SkillClassCreate(name='名'*20,test_stage_id=1,description='说'*500,
            input_description='入'*200,output_description='出'*200,template=template)
        row=await self.service.create(data,self.user)
        stored=await DeveloperSkillClass.get(id=row['id'])
        self.assertEqual(stored.template,template)
        self.assertEqual(stored.update_user_login_name,'u1')
        update=SkillClassUpdate(**data.model_dump(),class_id=row['id'],expected_revision=1)
        await self.service.update(update,self.user)
        stored=await DeveloperSkillClass.get(id=row['id'])
        self.assertEqual(stored.create_user_login_name,'u1');self.assertEqual(stored.update_user_login_name,'u1')
        for key,limit in [('name',20),('description',500),('input_description',200),('output_description',200)]:
            with self.subTest(field=key),self.assertRaises(ValidationError):
                SkillClassCreate.model_validate({**data.model_dump(),key:'字'*(limit+1)})

    async def test_superuser_cannot_edit_someone_elses_class(self):
        row=await self.create()
        admin=SimpleNamespace(username='u2',alias='Admin',id=2,is_superuser=True)
        visible=await self.service.detail(row['id'],admin)
        self.assertFalse(visible['can_edit']);self.assertFalse(visible['can_delete'])
        with self.assertRaises(DeveloperError) as denied:
            await self.service.update(SkillClassUpdate(**self.data('不允许').model_dump(),class_id=row['id'],expected_revision=1),admin)
        self.assertEqual(denied.exception.status_code,403)

    async def test_no_token_rejected_and_invalid_query_ids(self):
        import httpx
        from fastapi import FastAPI
        from applications.wrq.agent.views.skill_class_view import skill_classes
        from applications.wrq.auth import AuthControl
        app=FastAPI();app.include_router(skill_classes,prefix='/skills')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            for route in ['/get-metadata','/list','/get?class_id=1']:
                self.assertEqual((await client.get('/skills/classes'+route)).status_code,401)
            app.dependency_overrides[AuthControl.is_authed]=lambda:self.user
            for query in ['class_id=0','class_id=-1','class_id=2147483648','class_id=abc']:
                self.assertNotEqual((await client.get('/skills/classes/get?'+query)).status_code,200)

    async def test_catalog_filter_relations_use_online_published_forms_and_keep_empty_classes(self):
        planning = await self.create('规划大类', 1)
        design = await self.create('设计大类', 2)
        empty = await self.create('零实现大类', 2)
        draft = await self.service.create(self.data('尚未发布', 1), self.user)
        a = await self.implementation(planning['id'], 'ONLINE')
        a.update_user_login_name = 'alice'
        new_version = await SkillVersion.create(skill_id=a.id, revision=2, create_user_login_name='u1')
        await SkillForm.create(skill_version_id=new_version.id, name='new draft', skill_class_id=design['id'],
                               description='draft', instructions='draft', technical_name='draft')
        a.current_version_id = new_version.id
        a.skill_classes_id = design['id']
        await a.save()
        b = await self.implementation(design['id'], 'ONLINE')
        b.update_user_login_name = ''
        b.create_user_login_name = 'bob'
        await b.save()
        offline = await self.implementation(planning['id'], 'OFFLINE')
        offline.update_user_login_name = 'offline'
        await offline.save()
        await self.implementation(draft['id'], 'ONLINE')
        with patch('applications.wrq.agent.services.skill_catalog_service.application_options', AsyncMock(return_value=[])):
            metadata = await SkillCatalogService().metadata()
        self.assertEqual(metadata['maintainers'], [{'id':'alice','name':'alice'}, {'id':'bob','name':'bob'}])
        self.assertEqual({(row['class_id'], row['maintainer']) for row in metadata['filter_relations']},
                         {(planning['id'], 'alice'), (design['id'], 'bob'), (empty['id'], '')})
        self.assertNotIn(draft['id'], {row['id'] for row in metadata['skill_classes']})

    async def test_delete_reason_groups_only_present_states_and_excludes_deleted(self):
        row = await self.create()
        for status in ['ONLINE', 'DRAFT', 'DRAFT', 'DEBUG_SUCCESS', 'OFFLINE']:
            await self.implementation(row['id'], status)
        deleted = await self.implementation(row['id'], 'DEBUG_FAILED')
        deleted.state = 1
        await deleted.save()
        detail = await self.service.detail(row['id'], self.user)
        self.assertEqual(detail['implementation_count'], 1)
        reason = detail['delete_disabled_reason']
        self.assertEqual(reason, '该大类下仍有未清理的技能：已上线实现 1 个、草稿 2 个、调试成功 1 个、已下线 1 个。请先清理后再删除该大类。')
        with self.assertRaises(DeveloperError) as error:
            await self.service.remove(SkillClassRemove(class_id=row['id'], expected_revision=1), self.user)
        self.assertEqual(str(error.exception), reason)

    async def test_offline_delete_checks_owner_preserves_history_and_unblocks_class(self):
        row = await self.create()
        skill = await self.implementation(row['id'], 'OFFLINE', row['id'])
        crud = DeveloperSkillCrud()
        with self.assertRaises(DeveloperError):
            await crud.delete_draft(skill.id, self.other)
        self.assertEqual((await Skill.get(id=skill.id)).state, 0)
        await crud.delete_draft(skill.id, self.user)
        self.assertEqual((await Skill.get(id=skill.id)).state, 1)
        self.assertTrue(await SkillVersion.filter(id=skill.current_version_id).exists())
        self.assertTrue(await SkillForm.filter(skill_version_id=skill.current_version_id).exists())
        self.assertTrue(await crud.name_available(skill.name))
        self.assertTrue((await self.service.detail(row['id'], self.user))['can_delete'])
        with self.assertRaises(DeveloperError):
            await crud.delete_draft(skill.id, self.user)

    async def test_delete_rejects_online_and_debug_states_without_changing_them(self):
        row = await self.create()
        crud = DeveloperSkillCrud()
        for status in ['ONLINE', 'DEBUGGING', 'DEBUG_SUCCESS', 'DEBUG_FAILED']:
            skill = await self.implementation(row['id'], status)
            with self.assertRaisesRegex(DeveloperError, '仅草稿或已下线'):
                await crud.delete_draft(skill.id, self.user)
            self.assertEqual((await Skill.get(id=skill.id)).state, 0)
        draft = await self.implementation(row['id'], 'DRAFT')
        await crud.delete_draft(draft.id, self.user)
        self.assertEqual((await Skill.get(id=draft.id)).state, 1)

    async def test_deleted_and_disabled_classes_not_selectable(self):
        row=await self.create()
        await DeveloperSkillClass.filter(id=row['id']).update(is_enabled=False)
        self.assertEqual((await self.service.metadata())['skill_classes'],[])
        with self.assertRaises(DeveloperError):await require_available_class(row['id'])
        # Disabled catalog is still visible for management/history; not usable for a new implementation.
        self.assertEqual((await self.service.list(self.user))['total'],1)


if __name__=='__main__':unittest.main()
