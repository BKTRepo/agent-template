import unittest
from types import SimpleNamespace

from tortoise import Tortoise
from applications.wrq.agent.models.agent_model import DeveloperSkillClass, TestStage
from applications.wrq.agent.schemas.skill_class_schema import SkillClassCreate, SkillClassUpdate, SkillClassRemove
from applications.wrq.agent.services.skill_class_service import SkillClassService
from applications.wrq.agent.services.developer_skill_crud import DeveloperError


class ClassVisibilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models':[
            'applications.wrq.agent.models.agent_model', 'applications.user.models.user_model']})
        await Tortoise.generate_schemas()
        await TestStage.create(id=1,code='design',name='测试设计')
        await TestStage.create(id=2,code='data',name='数据准备')
        self.owner=SimpleNamespace(username='owner',id=1)
        self.other=SimpleNamespace(username='other',id=2,is_superuser=True)
        self.service=SkillClassService()
        self.form=dict(name='测试大类',test_stage_id=1,description='原说明',input_description='数据库输入',output_description='数据库输出',template='模板')

    async def asyncTearDown(self):
        await Tortoise.close_connections()

    async def create(self,name='测试大类',stage=1):
        return await self.service.create(SkillClassCreate(**{**self.form,'name':name,'test_stage_id':stage}),self.owner)

    async def publish(self,row):
        return await self.service.publish(SkillClassRemove(class_id=row['id'],expected_revision=row['revision']),self.owner)

    async def test_private_draft_visible_only_to_owner_even_for_admin(self):
        row=await self.create()
        own=await self.service.list(self.owner,test_stage_id=1)
        self.assertEqual(own['total'],1)
        self.assertEqual(own['summary']['total'],0)
        self.assertEqual([s['count'] for s in own['summary']['stages']],[0,0])
        self.assertEqual((await self.service.list(self.other))['total'],0)
        for viewer in (self.other,None):
            with self.assertRaises(DeveloperError) as denied:
                await self.service.detail(row['id'],viewer)
            self.assertEqual(denied.exception.status_code,404)

    async def test_counts_exclude_drafts_but_pagination_includes_own_drafts(self):
        public=await self.publish(await self.create())
        for n in range(3): await self.create('草稿'+str(n),2)
        own=await self.service.list(self.owner,test_stage_id=2,page_size=2,page=2)
        self.assertEqual((own['total'],own['pages'],len(own['items'])),(3,2,1))
        self.assertEqual(own['summary']['total'],1)
        self.assertEqual([s['count'] for s in own['summary']['stages']],[1,0])
        self.assertEqual((await self.service.list(self.other,test_stage_id=2))['total'],0)
        self.assertEqual((await self.service.list(self.other))['items'][0]['id'],public['id'])

    async def test_pending_edits_keep_released_name_stage_contract_and_count_for_others(self):
        row=await self.publish(await self.create())
        saved=await self.service.update(SkillClassUpdate(**{**self.form,'name':'未发布新名','test_stage_id':2,
            'input_description':'未发布输入','output_description':'未发布输出'},class_id=row['id'],expected_revision=row['revision']),self.owner)
        public=await self.service.detail(row['id'],self.other)
        self.assertEqual((public['name'],public['test_stage_id'],public['input_description'],public['output_description']),
                         ('测试大类',1,'数据库输入','数据库输出'))
        self.assertEqual(public['publication_status'],'PUBLISHED')
        self.assertFalse(public['has_unpublished_changes'])
        self.assertEqual((await self.service.list(self.other,test_stage_id=2))['total'],0)
        self.assertEqual((await self.service.list(self.other,test_stage_id=1))['summary']['total'],1)
        self.assertEqual((await self.service.detail(row['id'],self.owner))['input_description'],'未发布输入')
        await self.publish(saved)
        new=await self.service.list(self.other,test_stage_id=2)
        self.assertEqual(new['items'][0]['name'],'未发布新名')
        self.assertEqual([s['count'] for s in new['summary']['stages']],[0,1])

    async def test_database_contract_fields_are_returned_without_writes(self):
        row=await self.create()
        await DeveloperSkillClass.filter(id=row['id']).update(input_schema={'description':'旧输入契约'},output_schema={'type':'array'})
        current=await self.service.detail(row['id'],self.owner)
        self.assertEqual((current['input_description'],current['output_description']),('数据库输入','数据库输出'))
        self.assertEqual(current['input_schema'],{'description':'旧输入契约'})
        self.assertEqual(current['revision'],row['revision'])
