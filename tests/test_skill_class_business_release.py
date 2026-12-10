import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from openpyxl import load_workbook
from tortoise import Tortoise

from applications.conversation.models.asset_model import Asset
from applications.conversation.services import asset_service
from applications.wrq.agent.models.agent_model import Skill, SkillVersion, SkillForm, TestStage
from applications.wrq.agent.schemas.agent_schema import DeveloperSkillForm
from applications.wrq.agent.schemas.skill_class_schema import SkillClassCreate, SkillClassUpdate, SkillClassRemove
from applications.wrq.agent.services.developer_skill_crud import DeveloperSkillCrud, DeveloperError
from applications.wrq.agent.services.skill_class_service import SkillClassService, require_available_class
from applications.wrq.agent.services.skill_catalog_service import SkillCatalogService
from applications.wrq.agent.services.overview_service import online_skills, skill_details
from applications.wrq.agent.services.overview_export import workbook_bytes


class BusinessReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models': [
            'applications.wrq.agent.models.agent_model', 'applications.user.models.user_model',
            'applications.chat.models.chat_model', 'applications.conversation.models.asset_model']})
        await Tortoise.generate_schemas()
        await TestStage.create(id=1, code='planning', name='测试规划')
        await TestStage.create(id=2, code='design', name='测试设计')
        self.user = SimpleNamespace(id=1, username='qa1', alias='QA')
        self.service = SkillClassService()
        self.values = dict(name='原发布名称', test_stage_id=1, description='原发布说明',
                           input_description='输入', output_description='输出', template='# 原模板')

    async def asyncTearDown(self):
        await Tortoise.close_connections()

    async def test_all_business_names_and_exports_switch_only_on_republish(self):
        draft = await self.service.create(SkillClassCreate(**self.values), self.user)
        row = await self.service.publish(SkillClassRemove(class_id=draft['id'], expected_revision=draft['revision']), self.user)
        skill = await Skill.create(name='上线技能', create_user_login_name='qa1',
                                   skill_classes_id=row['id'], display_status='ONLINE')
        version = await SkillVersion.create(skill_id=skill.id, revision=1, version='1.0.0', create_user_login_name='qa1')
        await SkillForm.create(skill_version_id=version.id, skill_class_id=row['id'], name=skill.name,
                               technical_name='release-test', description='说明', instructions='执行步骤')
        skill.current_version_id = skill.published_version_id = version.id
        await skill.save()
        asset = await Asset.create(name='已有资产', skill_classes_id=row['id'], application_identify='app',
                                   created_by=self.user.id, source_artifact_id='release-test')
        edited = await self.service.update(SkillClassUpdate(**{**self.values, 'name': '新发布名称',
            'test_stage_id': 2, 'description': '新发布说明'}, class_id=row['id'], expected_revision=row['revision']), self.user)
        new_form = DeveloperSkillForm(name='新建技能', class_id=row['id'], application_paso='app',
            description='描述', instructions='执行步骤', resource_usage='参考资料')
        apps = [{'id': 'app', 'name': '应用'}]
        for published, expected_name, expected_stage in [(False, '原发布名称', 1), (True, '新发布名称', 2)]:
            if published:
                await self.service.publish(SkillClassRemove(class_id=row['id'], expected_revision=edited['revision']), self.user)
            with self.subTest(published=published), \
                 patch('applications.wrq.agent.services.developer_service_v2.application_options', AsyncMock(return_value=apps)), \
                 patch('applications.wrq.agent.services.skill_catalog_service.application_options', AsyncMock(return_value=apps)), \
                 patch('applications.wrq.agent.services.overview_service.application_options', AsyncMock(return_value=apps)), \
                 patch('applications.conversation.services.asset_quantity.content_quantity', return_value='0'):
                # 新建/切换大类校验、开发者列表/知识挂载、技能中心/助手统一使用已发布内容。
                await DeveloperSkillCrud().validate(new_form, self.user)
                self.assertEqual((await require_available_class(row['id'])).id, row['id'])
                developer = await DeveloperSkillCrud().metadata()
                catalog = await SkillCatalogService().metadata()
                for options in [developer['skill_classes'], developer['filter_skill_classes'], catalog['skill_classes']]:
                    self.assertEqual(options[0]['name'], expected_name)
                    self.assertEqual(options[0]['test_stage_id'], expected_stage)
                self.assertEqual((await SkillCatalogService().class_detail(row['id']))['name'], expected_name)
                self.assertEqual((await asset_service.overview(self.user))['classes'][0]['name'], expected_name)
                self.assertEqual((await asset_service.serialize([asset], self.user))[0]['class_name'], expected_name)
                # 总览在册/新增明细与 Excel 导出都不能提前泄漏草稿名。
                for by_creation in [False, True]:
                    details = await skill_details(online_skills(), by_creation=by_creation, page=1, page_size=10)
                    self.assertEqual(details['items'][0]['skill_class_name'], expected_name)
                    book = load_workbook(io.BytesIO(workbook_bytes('new_skills' if by_creation else 'online_skills', details['items'])))
                    try:
                        self.assertEqual(book.active.cell(2, 2).value, expected_name)
                    finally:
                        book.close()

    async def test_never_published_class_remains_unavailable(self):
        row = await self.service.create(SkillClassCreate(**self.values), self.user)
        self.assertEqual((await self.service.metadata())['skill_classes'], [])
        with self.assertRaisesRegex(DeveloperError, '尚未发布'):
            await require_available_class(row['id'])
