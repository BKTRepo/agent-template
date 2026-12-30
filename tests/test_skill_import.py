"""Run with .venv/Scripts/python.exe -m unittest discover -s tests -p test_skill_import.py."""
import asyncio
from datetime import timedelta
import io
import json
import os
import time
from pathlib import Path
import stat
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import zipfile

from fastapi import UploadFile
from tortoise import Tortoise
from tortoise.timezone import now
from configure import PROJECT_CONFIG
from applications.wrq.agent.models.agent_model import (Skill, SkillForm, SkillVersion, SkillResourceBinding,
    ResourceCategory, DeveloperSkillClass, Source, SkillImportBatch)
from applications.wrq.agent.schemas.agent_schema import DeveloperSkillForm, DeveloperDebugResult
from applications.wrq.agent.schemas.skill_import_schema import ImportManifest, ImportConfirm, ImportNameCheck
from applications.wrq.agent.schemas.skill_package_schema import SkillDeveloperForm
from applications.wrq.agent.services.developer_skill_crud import DeveloperError
from applications.wrq.agent.services.skill_import_service import SkillImportService, import_limits, zip_entry_path
from applications.wrq.agent.services.skill_package_service import SkillPackageService
from applications.wrq.markdown_storage import read_markdown

RAW = b'---\nname: imported-test\ndescription: |\n  Imported description\ncompatibility: Python 3\nlicense: MIT\n---\n\n# Steps\nRead [config](data/config.json).\n'
SIMPLE = b'---\nname: simple-skill\ndescription: A skill\n---\nBody'


def package(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path, content in files:
            archive.writestr(path, content)
    return data.getvalue()


class ImportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='skill-import-test-')
        self.root = Path(self.temp.name)
        self.config = patch.object(PROJECT_CONFIG, 'SKILL_BUILD_DIR', str(self.root))
        self.config.start()
        self.patches = [
            patch('applications.wrq.agent.services.developer_service_v2.application_options', AsyncMock(return_value=[{'id':'app','name':'Test'}])),
            patch('applications.wrq.agent.services.knowledge_notification_service.sync_mounts', AsyncMock()),
            patch('applications.wrq.agent.services.knowledge_notification_service.lock_mount_knowledge', AsyncMock()),
        ]
        for mocked in self.patches: mocked.start()
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models':['applications.wrq.agent.models.agent_model','applications.user.models.user_model']}, use_tz=False, timezone='Asia/Shanghai')
        await Tortoise.generate_schemas()
        await DeveloperSkillClass.create(id=1, name='Testing', publication_status='PUBLISHED', published_revision=1)
        await ResourceCategory.create(code='custom', name='自定义资源')
        self.user = SimpleNamespace(username='user1', id=1, alias='User')
        self.service = SkillImportService(self.root)
        # Draft/edit/retry tests isolate the dev branch's post-import publisher.
        # Dedicated publication tests below stop this patch and run it for real.
        self.publication_patch = patch.object(SkillImportService, 'publish_import', AsyncMock())
        self.publication_patch.start()
        self.addCleanup(self.publication_patch.stop)

    async def asyncTearDown(self):
        await Tortoise.close_connections()
        for mocked in reversed(self.patches): mocked.stop()
        self.config.stop()
        self.temp.cleanup()

    async def prepare(self, files, mode='directory', replaces_import_id=None, selected_root=None, defer_persistence=False):
        uploads = [UploadFile(filename=Path(name).name, file=io.BytesIO(content)) for name,content in files]
        manifest = ImportManifest(upload_mode=mode, files=[{'index':index,'path':name} for index,(name,_) in enumerate(files)], replaces_import_id=replaces_import_id, selected_root=selected_root)
        return await self.service.prepare(uploads, manifest, self.user, defer_persistence=defer_persistence)

    def selection(self, batch, name='Imported'):
        return ImportConfirm(import_id=batch['import_id'], items=[{'item_id':batch['items'][0]['item_id'], 'name':name,'class_id':1,'application_paso':'app',
            'expected_revision':batch['items'][0]['selection'].get('expected_revision')}])

    def staged_directories(self):
        return [path for path in self.service.staging.iterdir() if path.is_dir() and len(path.name)==32]

    async def test_structured_compatibility_import_edit_debug_publish_and_roundtrip(self):
        from common.skill_validation import parse_definition, validate_files, read_directory
        from applications.wrq.agent.models.agent_model import SkillImportItem
        from applications.wrq.agent.services.skill_catalog_service import SkillCatalogService
        original = RAW.replace(b'compatibility: Python 3', (
            'compatibility:\n  tools: Read, Write, Bash\n'
            '  scripts:\n    - scripts/helper.py\n    - scripts/missing.py\n'
            '  references:\n    - data/config.json\n'
            '  requirements: 需要本地 istui_script 完整工程，必须保留此说明。').encode())
        uploaded = package([('external/SKILL.md', original), ('external/data/config.json', b'{}'),
                            ('external/scripts/helper.py', b'print("not executed")')])
        batch = await self.prepare([('offline.zip', uploaded)], 'zip', defer_persistence=True)
        item = batch['items'][0]
        self.assertTrue(item['valid'], item['errors'])
        self.assertTrue(any('scripts/missing.py' in text for text in item['warnings']))
        self.assertTrue(any('不会因导入自动授权' in text for text in item['warnings']))
        self.assertFalse(any('缺少' in text and 'data/config.json' in text for text in item['warnings']))
        result = await self.service.confirm(self.selection(batch), self.user)
        self.assertEqual(result['items'][0]['status'], 'SUCCEEDED', result)
        skill = await Skill.get(id=result['items'][0]['skill_id'])
        saved = await SkillForm.get(skill_version_id=skill.current_version_id)
        self.assertIsInstance(saved.compatibility, str)
        self.assertIn('istui_script', saved.compatibility)
        parse_definition(read_markdown(saved.skill_markdown_path))
        record = await SkillImportItem.get(id=item['item_id'])
        provenance = json.loads((self.root / record.payload['original_snapshot']).read_text(encoding='utf-8'))
        self.assertEqual(provenance['skill_id'], skill.id)
        self.assertEqual((self.root / provenance['files'][0]['storage_key']).read_bytes(), uploaded)
        # Editing values above the old limit must remain lossless through build,
        # debug registration, publication, public package validation and reimport.
        bindings = await SkillResourceBinding.filter(skill_version_id=skill.current_version_id).order_by('sort_order')
        resources = [{'fileId': row.file_id, 'relativePath': row.relative_path, 'category': '自定义资源'} for row in bindings]
        compatibility = saved.compatibility + '\n' + '环境要求' * 160
        form = DeveloperSkillForm(name=saved.name, class_id=1, application_paso='app',
            expected_revision=skill.current_revision, description=saved.description, instructions=saved.instructions,
            technical_name=saved.technical_name, compatibility=compatibility,
            resource_usage=saved.resource_usage, uploaded_resources=resources)
        await self.service.crud.save(skill.id, self.user, form)
        await skill.refresh_from_db()
        build = await SkillPackageService().build_form(SkillDeveloperForm(skill_id=skill.id, skill_name=form.name,
            description=form.description, instructions=form.instructions, skill_class_id=1, application_paso='app',
            resource_usage=form.resource_usage, compatibility=compatibility), self.user, [])
        header, _ = validate_files(read_directory(build['skill_directory']))
        self.assertEqual(header['compatibility'], compatibility)
        self.assertNotIn('import-originals', '\n'.join(entry['path'] for entry in build['files']))
        run = DeveloperDebugResult(run_id='compatibility-debug', skill_version_id=skill.current_version_id, build_id=build['build_id'])
        self.user.is_superuser = False
        with patch('applications.zhaoyunlong.services.online_debug_run_service.OnlineDebugRunService.get_authorized_run', AsyncMock()), \
             patch.object(self.service.crud.sandbox, 'get', AsyncMock(return_value={'status': 'PASSED'})):
            debugged = await self.service.crud.record_debug_result(skill.id, self.user, run)
            published = await self.service.crud.publish(skill.id, self.user)
        self.assertEqual(debugged.display_status, 'DEBUG_SUCCESS')
        self.assertEqual(published.display_status, 'ONLINE')
        catalog = SkillCatalogService()
        _, public_build, version = await catalog.package(skill.id, build['build_id'], online=True)
        download, _ = SkillPackageService()._published_archive(public_build, version.version)
        reimported = await self.prepare([('download.zip', download)], 'zip')
        self.assertTrue(reimported['items'][0]['valid'], reimported)
        confirmed = await self.service.confirm(self.selection(reimported, 'Reimported'), self.user)
        self.assertEqual(confirmed['items'][0]['status'], 'SUCCEEDED', confirmed)
        copy = await Skill.get(id=confirmed['items'][0]['skill_id'])
        self.assertEqual((await SkillForm.get(skill_version_id=copy.current_version_id)).compatibility, compatibility)

    async def test_compatibility_lists_and_null_are_import_only_adaptations(self):
        for index, value in enumerate(('null', '[]', '[Python, Docker]', '{}')):
            with self.subTest(value=value):
                raw = SIMPLE.replace(b'---\nBody', ('compatibility: ' + value + '\n---\nBody').encode())
                batch = await self.prepare([('SKILL.md', raw)], 'file')
                self.assertTrue(batch['items'][0]['valid'], batch)
                result = await self.service.confirm(self.selection(batch, f'Adapted {index}'), self.user)
                self.assertEqual(result['items'][0]['status'], 'SUCCEEDED', result)

    async def test_structured_compatibility_preserves_dev_auto_publication(self):
        self.publication_patch.stop()
        from common.skill_validation import read_archive, validate_files
        raw = SIMPLE.replace(b'---\nBody', b'compatibility: [Python, Docker]\n---\nBody')
        batch = await self.prepare([('SKILL.md', raw)], 'file')
        result = await self.service.confirm(self.selection(batch), self.user)
        self.assertEqual(result['items'][0]['status'], 'SUCCEEDED', result)
        skill = await Skill.get(id=result['items'][0]['skill_id'])
        self.assertEqual(skill.display_status, 'ONLINE')
        version = await SkillVersion.get(id=skill.published_version_id)
        built = await SkillPackageService().get(skill.id, version.build_id, self.user, verify=True)
        download, _ = SkillPackageService()._published_archive(built, version.version)
        header, _ = validate_files(read_archive(download))
        self.assertIsInstance(header['compatibility'], str)
        self.assertIn('Python', header['compatibility'])
        self.assertIn('Docker', header['compatibility'])

    async def test_oversized_adapted_metadata_never_truncates_or_creates_draft(self):
        for value in ('x' * 5001, '{requirements: ' + 'x' * 5000 + '}'):
            raw = SIMPLE.replace(b'---\nBody', ('compatibility: ' + value + '\n---\nBody').encode())
            batch = await self.prepare([('SKILL.md', raw)], 'file')
            self.assertFalse(batch['items'][0]['valid'])
            self.assertIn('5000', batch['items'][0]['errors'][0])
        self.assertEqual(await Skill.all().count(), 0)

    async def test_original_upload_tamper_rolls_back_draft(self):
        from applications.wrq.agent.models.agent_model import SkillImportItem
        uploaded = package([('s/SKILL.md', SIMPLE)])
        batch = await self.prepare([('original.zip', uploaded)], 'zip')
        item = await SkillImportItem.get(id=batch['items'][0]['item_id'])
        original = self.service.directory(batch['import_id']) / item.payload['original_uploads'][0]['storage']
        original.write_bytes(b'tampered')
        result = await self.service.confirm(self.selection(batch), self.user)
        self.assertEqual(result['items'][0]['status'], 'FAILED')
        self.assertEqual(await Skill.all().count(), 0)
        self.assertEqual(list((self.root / 'import-originals').rglob('manifest.json')), [])

    async def test_directory_import_edit_build_and_retry(self):
        batch = await self.prepare([('bundle/skill/SKILL.md', RAW), ('bundle/skill/data/config.json', b'{}'),
                                    ('bundle/skill/other/config.json', b'{}'), ('bundle/skill/__init__.py', b'')])
        self.assertTrue(batch['items'][0]['valid'])
        request = self.selection(batch)
        result = await self.service.confirm(request, self.user)
        self.assertEqual(result['items'][0]['errors'], [])
        skill = await Skill.get(id=result['items'][0]['skill_id'])
        self.assertEqual(skill.display_status, 'DRAFT')
        version = await SkillVersion.get(id=skill.current_version_id)
        form = await SkillForm.get(skill_version_id=version.id)
        self.assertEqual(form.definition_origin, 'import')
        self.assertEqual(version.change_source, 'local_import')
        self.assertEqual(form.description, 'Imported description')
        self.assertEqual(form.name, 'Imported')
        self.assertEqual(form.skill_class_id, 1)
        self.assertEqual(form.application_paso, 'app')
        self.assertEqual(form.instructions, '# Steps\nRead [config](data/config.json).')
        self.assertEqual(form.resource_usage, '相关参考资料、模板及脚本见附件，请结合执行指令使用。')
        bindings = await SkillResourceBinding.filter(skill_version_id=version.id).order_by('sort_order')
        custom = await ResourceCategory.get(code='custom')
        self.assertTrue(all(row.source_type == 'upload' for row in bindings))
        self.assertTrue(all(row.category_id == custom.id for row in await Source.all()))
        self.assertEqual({b.relative_path for b in bindings}, {'data/config.json','other/config.json','__init__.py'})
        self.assertEqual(await Source.all().count(), 2)
        await self.service.confirm(request, self.user)
        self.assertEqual(await Skill.all().count(), 1)
        # 大类待重新发布期间，已有实现仍能沿用原契约保存、构建及登记调试。
        await DeveloperSkillClass.filter(id=1).update(publication_status='DRAFT', revision=2,
            description='尚未发布的描述', published_content={'name': 'Testing', 'description': '原发布描述', 'test_stage_id': None})
        resources = [{'fileId':b.file_id,'relativePath':b.relative_path,'category':'自定义资源'} for b in bindings]
        edited = DeveloperSkillForm(name='Renamed',class_id=1,application_paso='app',description='Updated',
            instructions=form.instructions + '\nAnother step.',technical_name=form.technical_name,
            resource_usage='See attachments', uploaded_resources=resources,expected_revision=1)
        await self.service.crud.save(skill.id, self.user, edited)
        await skill.refresh_from_db()
        form = await SkillForm.get(skill_version_id=skill.current_version_id)
        self.assertIn('license: MIT', read_markdown(form.skill_markdown_path))
        self.assertIn('Another step.', read_markdown(form.skill_markdown_path))
        build = await SkillPackageService().build_form(SkillDeveloperForm(skill_id=skill.id,skill_name='Renamed',
            description='Updated',instructions=edited.instructions,skill_class_id=1,application_paso='app',
            resource_usage='See attachments'), self.user, [])
        paths = {entry['path'] for entry in build['files']}
        self.assertIn('data/config.json', paths)
        self.assertIn('other/config.json', paths)
        self.assertNotIn('assets/data/config.json', paths)
        raw = (Path(build['skill_directory'])/'SKILL.md').read_text(encoding='utf-8')
        self.assertIn('license: MIT',raw)
        self.assertIn('description: Updated', raw)
        self.assertIn('Another step.',raw)
        self.assertEqual(raw.count('<!-- platform-resources:start -->'),0)
        self.assertIn('Read [config](data/config.json).', raw)
        await skill.refresh_from_db()
        self.assertEqual(skill.display_status, 'DRAFT')
        current_version = await SkillVersion.get(id=skill.current_version_id)
        self.assertEqual(current_version.change_source, 'platform')
        with zipfile.ZipFile(current_version.package_storage_key) as package:
            self.assertEqual(current_version.package_file_count, sum(not item.is_dir() for item in package.infolist()))
        # Reusing a pre-migration build fills the metric without rebuilding it.
        expected_count = current_version.package_file_count
        await SkillVersion.filter(id=current_version.id).update(package_file_count=None)
        repeated_build = await SkillPackageService().build_form(SkillDeveloperForm(skill_id=skill.id,skill_name='Renamed',
            description='Updated',instructions=edited.instructions,skill_class_id=1,application_paso='app',
            resource_usage='See attachments'), self.user, [])
        await current_version.refresh_from_db()
        self.assertEqual(repeated_build['build_id'], current_version.build_id)
        self.assertEqual(current_version.package_file_count, expected_count)
        await skill.refresh_from_db()
        self.assertEqual(skill.display_status, 'DRAFT')
        self.assertFalse(skill.last_debug_run_id)
        self.user.is_superuser = False
        run = DeveloperDebugResult(run_id='pending-class-debug', skill_version_id=current_version.id, build_id=current_version.build_id)
        with patch('applications.zhaoyunlong.services.online_debug_run_service.OnlineDebugRunService.get_authorized_run', AsyncMock()), \
             patch.object(self.service.crud.sandbox, 'get', AsyncMock(side_effect=[{'status': 'QUEUED'}, {'status': 'PASSED'}])):
            await self.service.crud.record_debug_result(skill.id, self.user, run)
            await skill.refresh_from_db()
            self.assertEqual(skill.display_status, 'DEBUGGING')
            self.assertEqual(skill.last_debug_run_id, run.run_id)
            debugged = await self.service.crud.record_debug_result(skill.id, self.user, run)
        self.assertEqual(debugged.display_status, 'DEBUG_SUCCESS')
        await DeveloperSkillClass.create(id=2, name='Other pending', publication_status='DRAFT', revision=2, published_revision=1)
        await self.service.crud.save(skill.id, self.user,
            edited.model_copy(update={'class_id': 2, 'expected_revision': skill.current_revision}))
        await skill.refresh_from_db()
        self.assertEqual(skill.skill_classes_id, 2)

    async def test_http_upload_confirm_and_status(self):
        import json
        import httpx
        from fastapi import FastAPI
        from applications.wrq.auth import AuthControl
        from applications.wrq.agent.views import skill_import_view
        app = FastAPI()
        app.include_router(skill_import_view.skill_import, prefix='/skills')
        app.dependency_overrides[AuthControl.is_authed] = lambda: self.user
        with patch.object(skill_import_view, 'service', self.service):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/skills/import/prepare', data={'manifest':json.dumps({'upload_mode':'file','files':[{'index':0,'path':'SKILL.md'}]})}, files=[('files',('SKILL.md',b'---\nname: simple-skill\ndescription: Test\n---\nBody','text/markdown'))])
                self.assertEqual(response.status_code,200,response.text)
                batch=response.json()['data']
                response=await client.post('/skills/import/confirm',json=self.selection(batch).model_dump())
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(response.json()['data']['items'][0]['status'],'SUCCEEDED')
                response=await client.get('/skills/import/status',params={'import_id':batch['import_id']})
                self.assertEqual(response.json()['data']['items'][0]['status'],'SUCCEEDED')
                response=await client.post('/skills/import/restart',json={'import_id':batch['import_id']})
                self.assertEqual(response.status_code,200,response.text)
                restarted=response.json()['data']
                self.assertEqual(restarted['import_id'],batch['import_id'])
                self.assertEqual(restarted['items'][0]['status'],'READY')
                self.assertIsNotNone(restarted['items'][0]['skill_id'])
                response=await client.post('/skills/import/check-names',json={'import_id':batch['import_id'],'items':[{'item_id':restarted['items'][0]['item_id'],'name':'Imported'}]})
                self.assertEqual(response.status_code,200,response.text)
                self.assertTrue(response.json()['data']['valid'])
                response=await client.post('/skills/import/prepare',data={'manifest':'{}'},files=[('files',('a.md',b'bad'))])
                self.assertEqual(response.json()['status'],'failure')
                for content in [b'broken zip', package([('valid/SKILL.md', SIMPLE), ('无关.pdf', b'%PDF')]), package([('乱码\ufffd/SKILL.md', SIMPLE)])]:
                    response=await client.post('/skills/import/prepare', data={'manifest':json.dumps({'upload_mode':'zip','files':[{'index':0,'path':'skills.zip'}]})}, files=[('files',('skills.zip',content,'application/zip'))])
                    self.assertEqual(response.status_code,400,response.text)
                    self.assertEqual(response.json()['status'],'failure')
        app.dependency_overrides.clear()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/skills/import/status',params={'import_id':batch['import_id']})
            self.assertEqual(response.status_code,401)

    async def test_imported_detail_without_legacy_metadata_version(self):
        from applications.wrq.markdown_storage import write_markdown
        from applications.wrq.agent.services.published_skill_version import display_skill_version
        simple=b'---\nname: legacy-import\ndescription: Description\nlicense: MIT\n---\nBody'
        batch=await self.prepare([('SKILL.md',simple)],'file')
        imported=await self.service.confirm(self.selection(batch),self.user)
        skill=await Skill.get(id=imported['items'][0]['skill_id'])
        form=await SkillForm.get(skill_version_id=skill.current_version_id)
        self.assertIn('version:',read_markdown(form.skill_markdown_path))
        for raw in [simple.decode(),simple.decode().replace('license: MIT','license: MIT\nmetadata:\n  display_name: Imported')]:
            form.skill_markdown_path=write_markdown(skill.id,raw)
            await form.save(update_fields=['skill_markdown_path'])
            detail=await self.service.crud.output(skill,self.user,knowledge_update_count=0)
            self.assertIn('version:',detail['skill_markdown'])
            self.assertIn('license: MIT',detail['skill_markdown'])
            self.assertTrue(detail['skill_markdown'].endswith('Body'))
            self.assertEqual(read_markdown(form.skill_markdown_path),raw)
        with self.assertRaises(ValueError):
            display_skill_version(simple.decode(),'1.0.0')

    async def test_changed_content_and_concurrent_retry(self):
        from applications.wrq.agent.models.agent_model import SkillImportItem
        batch=await self.prepare([('s/SKILL.md',RAW),('s/data/config.json',b'{}')])
        item=await SkillImportItem.get(id=batch['items'][0]['item_id'])
        path=self.service.directory(batch['import_id'])/item.payload['attachments'][0]['storage']
        path.write_bytes(b'changed')
        result=await self.service.confirm(self.selection(batch),self.user)
        self.assertEqual(result['items'][0]['status'],'FAILED')
        self.assertEqual(await Skill.all().count(),0)
        path.write_bytes(b'{}')
        request=self.selection(batch)
        results=await asyncio.gather(self.service.confirm(request,self.user),self.service.confirm(request,self.user))
        self.assertTrue(all(result['items'][0]['status']=='SUCCEEDED' for result in results))
        self.assertEqual(await Skill.all().count(),1)

    async def test_reclassify_imported_json_and_owner_isolation(self):
        from applications.wrq.agent.services.source_service import SourceService
        await ResourceCategory.create(code='reference',name='参考资料')
        batch=await self.prepare([('s/SKILL.md',RAW),('s/data/config.json',b'{}')])
        result=await self.service.confirm(self.selection(batch),self.user)
        self.assertEqual(result['items'][0]['status'],'SUCCEEDED')
        service=SourceService(self.root/'sources')
        rows=await service.upload([UploadFile(filename='config.json',file=io.BytesIO(b'{}'))],['reference'],self.user)
        self.assertEqual(rows[0]['category'],'参考资料')
        other_rows=await service.upload([UploadFile(filename='config.json',file=io.BytesIO(b'{}'))],['reference'],SimpleNamespace(username='other'))
        self.assertNotEqual(rows[0]['fileId'],other_rows[0]['fileId'])
        self.assertEqual((await Source.get(id=other_rows[0]['fileId'])).create_user_login_name,'other')

    async def test_new_import_publishes_and_is_idempotent(self):
        self.publication_patch.stop()
        batch = await self.prepare([('skill.md', b'---\nname: simple-skill\ndescription: A skill\n---\nBody')], 'file')
        request = self.selection(batch)
        first = await self.service.confirm(request, self.user)
        item = first['items'][0]
        self.assertEqual(item['status'], 'SUCCEEDED', item['errors'])
        skill = await Skill.get(id=item['skill_id'])
        version = await SkillVersion.get(id=skill.published_version_id)
        self.assertEqual(skill.display_status, 'ONLINE')
        self.assertEqual(version.id, skill.current_version_id)
        self.assertTrue(version.build_id)
        await SkillPackageService().get(skill.id, version.build_id, self.user, verify=True)
        second = await self.service.confirm(request, self.user)
        self.assertEqual(second['items'][0]['skill_id'], skill.id)
        from applications.wrq.agent.models.agent_model import SkillPublication
        self.assertEqual(await SkillPublication.filter(skill_id=skill.id, action='PUBLISH').count(), 1)

    async def test_failed_publication_reuses_completed_build(self):
        self.publication_patch.stop()
        from applications.wrq.agent.models.agent_model import SkillPublication
        batch = await self.prepare([('skill.md', b'---\nname: simple-skill\ndescription: A skill\n---\nBody')], 'file')
        request = self.selection(batch)
        with patch.object(SkillPublication, 'create', AsyncMock(side_effect=RuntimeError('temporary'))):
            result = await self.service.confirm(request, self.user)
        self.assertEqual(result['items'][0]['status'], 'FAILED')
        skill = await Skill.get(id=result['items'][0]['skill_id'])
        version = await SkillVersion.get(id=skill.current_version_id)
        self.assertTrue(version.build_id)
        result = await self.service.confirm(request, self.user)
        self.assertEqual(result['items'][0]['status'], 'SUCCEEDED', result['items'][0]['errors'])
        self.assertEqual(await SkillPublication.filter(skill_id=skill.id).count(), 1)

    async def test_failed_build_can_retry_without_duplicate(self):
        self.publication_patch.stop()
        batch = await self.prepare([('skill.md', b'---\nname: simple-skill\ndescription: A skill\n---\nBody')], 'file')
        request = self.selection(batch)
        with patch.object(self.service, 'publish_import', AsyncMock(side_effect=RuntimeError('temporary'))):
            result = await self.service.confirm(request, self.user)
        self.assertEqual(result['items'][0]['status'], 'FAILED')
        item_id = result['items'][0]['skill_id']
        result = await self.service.confirm(request, self.user)
        self.assertEqual(result['items'][0]['status'], 'SUCCEEDED', result['items'][0]['errors'])
        self.assertEqual(result['items'][0]['skill_id'], item_id)
        self.assertEqual(await Skill.all().count(), 1)


    async def test_single_markdown_no_attachments(self):
        result = await self.prepare([('skill.md', b'---\nname: simple-skill\ndescription: A skill\n---\nDo the work')], 'file')
        self.assertTrue(result['items'][0]['valid'])
        imported = await self.service.confirm(self.selection(result), self.user)
        self.assertEqual(imported['items'][0]['status'],'SUCCEEDED')
        self.assertEqual(await SkillResourceBinding.all().count(),0)

    async def test_partial_failure_and_retry(self):
        simple = b'---\nname: simple-skill\ndescription: Test\n---\nBody'
        batch = await self.prepare([('one/SKILL.md', simple),('two/SKILL.md',simple)])
        request = ImportConfirm(import_id=batch['import_id'],items=[{'item_id':row['item_id'],'name':'Same','class_id':1,'application_paso':'app'} for row in batch['items']])
        result = await self.service.confirm(request,self.user)
        self.assertEqual(sorted(row['status'] for row in result['items']),['FAILED','SUCCEEDED'])
        failed = next(row for row in result['items'] if row['status']=='FAILED')
        request.items = [request.items[0].model_copy(update={'item_id':failed['item_id'],'name':'Different'})]
        await self.service.confirm(request,self.user)
        self.assertEqual(await Skill.all().count(),2)

    async def test_zip_and_invalid_roots(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data,'w') as archive:
            archive.writestr('pack/skill/SKILL.md',RAW)
            archive.writestr('pack/skill/data/config.json','{}')
        batch = await self.prepare([('skill.zip',data.getvalue())],'zip')
        self.assertTrue(batch['items'][0]['valid'])
        bad = await self.prepare([('root/SKILL.md',RAW),('root/child/SKILL.md',RAW)])
        self.assertTrue(all(not row['valid'] for row in bad['items']))

    async def test_chinese_zip_names_legacy_gbk_and_utf8(self):
        class GbkZipInfo(zipfile.ZipInfo):
            def _encodeFilenameFlags(self):
                return self.filename.encode('gbk'), self.flag_bits & ~0x800
        for legacy in [False, True]:
            data=io.BytesIO()
            root='04-工单信息'
            definition='---\nname: simple-skill\ndescription: 工单查询\n---\n读取[规则](资料/规则.json)。'
            with zipfile.ZipFile(data,'w') as archive:
                for path,content in [(root+'/SKILL.md',definition),(root+'/资料/规则.json','{}')]:
                    archive.writestr(GbkZipInfo(path) if legacy else path,content.encode('utf-8'))
            batch=await self.prepare([('skills.zip',data.getvalue())],'zip')
            item=batch['items'][0]
            self.assertTrue(item['valid'],item['errors'])
            self.assertEqual(item['root_path'],root)
            self.assertEqual(item['default_name'],root)
            self.assertEqual(item['attachments'][0]['path'],'资料/规则.json')

    async def test_single_zip_with_two_chinese_skill_folders(self):
        class GbkZipInfo(zipfile.ZipInfo):
            def _encodeFilenameFlags(self):
                return self.filename.encode('gbk'), self.flag_bits & ~0x800
        roots = ['技能合集/04-测试用例生成', '技能合集/05-接口规格提取与比对']
        for legacy in [False, True]:
            data = io.BytesIO()
            with zipfile.ZipFile(data, 'w') as archive:
                for index, root in enumerate(roots):
                    for path, content in [(root + '/SKILL.md', '---\nname: simple-skill\ndescription: 生成测试方案\n---\n读取[资料](附件/参考资料.json)。'),
                                          (root + '/附件/参考资料.json', '{}')]:
                        archive.writestr(GbkZipInfo(path) if legacy else path, content.encode('utf-8'))
            batch = await self.prepare([('技能合集.zip', data.getvalue())], 'zip')
            self.assertEqual(len(batch['items']), 2)
            self.assertEqual({item['root_path'] for item in batch['items']}, set(roots))
            self.assertEqual({item['default_name'] for item in batch['items']}, {root.split('/')[-1] for root in roots})
            for item in batch['items']:
                self.assertTrue(item['valid'], item['errors'])
                self.assertEqual(item['attachments'][0]['path'], '附件/参考资料.json')

    async def test_lossy_zip_filename_rejects_entire_batch(self):
        for damaged_path in ['合集/04-\ufffd\ufffd/SKILL.md', '合集/正常技能/附件/\ufffd.json']:
            data = io.BytesIO()
            with zipfile.ZipFile(data, 'w') as archive:
                archive.writestr('合集/正常技能/SKILL.md', '---\nname: simple-skill\ndescription: 正常技能\n---\n正文')
                archive.writestr(damaged_path, '---\nname: simple-skill\ndescription: 另一技能\n---\n正文')
            with self.assertRaisesRegex(DeveloperError, '名称已损坏.*重新解压'):
                await self.prepare([('技能合集.zip', data.getvalue())], 'zip')
        with self.assertRaisesRegex(DeveloperError, '名称已损坏'):
            await self.prepare([('技能\ufffd/SKILL.md', RAW)])
        self.assertEqual(await SkillImportBatch.all().count(), 0)
        self.assertEqual(self.staged_directories(), [])

    async def test_directory_with_multiple_zips_and_unrelated_pdf(self):
        def pack(name, valid=True):
            data=io.BytesIO()
            with zipfile.ZipFile(data,'w') as archive:
                if valid:
                    archive.writestr('SKILL.md','---\nname: simple-skill\ndescription: A skill\n---\nBody')
                    archive.writestr('assets/rules.json','{}')
                else:
                    archive.writestr('README.md','ordinary project')
            return (name,data.getvalue())
        first=pack('2026-11/04-测试用例.zip')
        second=pack('2026-11/05-接口检查.zip')
        batch=await self.prepare([first,second])
        valid=[item for item in batch['items'] if item['valid']]
        self.assertEqual(len(valid),2)
        self.assertEqual({item['default_name'] for item in valid},{'04-测试用例','05-接口检查'})
        self.assertEqual({item['source_path'] for item in valid},{first[0],second[0]})
        self.assertTrue(all(item['attachments'][0]['path']=='assets/rules.json' for item in valid))
        for extras in [[('2026-11/试卷.pdf',b'%PDF')],[pack('2026-11/非技能.zip',False)]]:
            with self.assertRaisesRegex(DeveloperError,'请移除后重新上传'):
                await self.prepare([first,second,*extras])
        self.assertEqual(await SkillImportBatch.all().count(),1)
        request=ImportConfirm(import_id=batch['import_id'],items=[{'item_id':item['item_id'],'name':item['default_name'],'class_id':1,'application_paso':'app'} for item in valid])
        imported=await self.service.confirm(request,self.user)
        self.assertEqual(sum(item['status']=='SUCCEEDED' for item in imported['items']),2)

    async def test_skill_folder_and_zip_keep_nested_zip_attachment(self):
        package=io.BytesIO()
        with zipfile.ZipFile(package,'w') as archive:
            archive.writestr('child/SKILL.md','---\nname: simple-skill\ndescription: Second\n---\nBody')
        batch=await self.prepare([('group/first/SKILL.md',b'---\nname: simple-skill\ndescription: First\n---\nBody'),
                                  ('group/first/assets/data.zip',b'opaque attachment'),
                                  ('group/second.zip',package.getvalue())])
        valid=[item for item in batch['items'] if item['valid']]
        self.assertEqual(len(valid),2)
        first=next(item for item in valid if item['default_name']=='first')
        self.assertEqual(first['attachments'][0]['path'],'assets/data.zip')
        self.assertEqual(sum(not item['valid'] for item in batch['items']),0)

    async def test_zip_traversal_and_symlink_rejected(self):
        for name, mode in [('../outside.md',0),('link',stat.S_IFLNK | 0o777)]:
            data=io.BytesIO()
            with zipfile.ZipFile(data,'w') as archive:
                info=zipfile.ZipInfo(name)
                info.external_attr=mode << 16
                archive.writestr(info,'outside')
            with self.assertRaises(DeveloperError):
                await self.prepare([('skill.zip',data.getvalue())],'zip')

    async def test_invalid_definition_missing_reference_and_ownership(self):
        for raw in [b'---\nname: simple-skill\ndescription: ""\n---\nBody', RAW, b'not a skill']:
            batch=await self.prepare([('SKILL.md',raw)],'file')
            self.assertFalse(batch['items'][0]['valid'])
        with self.assertRaises(DeveloperError):
            await self.service.status(batch['import_id'],SimpleNamespace(username='other'))

    async def test_expired_batch_and_tampered_attachment(self):
        batch=await self.prepare([('s/SKILL.md',RAW),('s/data/config.json',b'{}')])
        await SkillImportBatch.filter(id=batch['import_id']).update(expires_at=now()-timedelta(seconds=1))
        result=await self.service.confirm(self.selection(batch),self.user)
        self.assertEqual(result['items'][0]['status'],'FAILED')
        self.assertEqual(await Skill.all().count(),0)
        old = time.time() - 25 * 3600
        os.utime(self.service.directory(batch['import_id']), (old, old))
        await self.service.cleanup_expired()
        self.assertFalse(self.service.directory(batch['import_id']).exists())

    async def test_upload_modes_and_nested_container_matrix(self):
        one = package([('SKILL.md', SIMPLE), ('说明.txt', b'attachment')])
        cases = [
            ('single-bom-crlf', [('SKILL.MD', b'\xef\xbb\xbf---\r\nname: simple-skill\r\ndescription: Test\r\n---\r\nBody')], 'file', 1),
            ('folder-minimal', [('一级/二级/技能/skill.md', SIMPLE)], 'directory', 1),
            ('two-folders', [('集合/一/SKILL.md', SIMPLE), ('集合/二/SKILL.md', SIMPLE)], 'directory', 2),
            ('zip-root', [('单技能.ZIP', one)], 'zip', 1),
            ('zip-two-folders', [('技能.zip', package([('一/SKILL.md', SIMPLE), ('二/SKILL.md', SIMPLE)]))], 'zip', 2),
            ('zip-of-zips', [('合集.zip', package([('一.zip', one), ('二.zip', one)]))], 'zip', 2),
            ('three-container-levels', [('合集.zip', package([('中间.zip', package([('内部.zip', one)]))]))], 'zip', 1),
            ('folder-mixed', [('集合/独立/SKILL.md', SIMPLE), ('集合/包.zip', one)], 'directory', 2),
            ('binary-and-empty-attachments', [('一/SKILL.md', SIMPLE), ('一/assets/a.bin', b'\x00\xff'), ('一/__init__.py', b'')], 'directory', 1),
        ]
        for label, files, mode, count in cases:
            with self.subTest(label=label):
                batch = await self.prepare(files, mode)
                self.assertEqual(len(batch['items']), count)
                self.assertTrue(all(item['valid'] for item in batch['items']), batch['items'])

    async def test_rejected_upload_matrix_leaves_no_batch_or_files(self):
        invalid_utf8 = bytearray(package([('x/SKILL.md', SIMPLE)]))
        for signature, flag_offset, filename_offset in [(b'PK\x03\x04', 6, 30), (b'PK\x01\x02', 8, 46)]:
            start = invalid_utf8.index(signature)
            struct.pack_into('<H', invalid_utf8, start + flag_offset, 0x800)
            invalid_utf8[start + filename_offset] = 0xff
        encrypted = bytearray(package([('SKILL.md', SIMPLE)]))
        for signature, offset in [(b'PK\x03\x04', 6), (b'PK\x01\x02', 8)]:
            start = encrypted.index(signature)
            struct.pack_into('<H', encrypted, start + offset, 1)
        unsupported = bytearray(package([('SKILL.md', SIMPLE)]))
        for signature, offset in [(b'PK\x03\x04', 8), (b'PK\x01\x02', 10)]:
            struct.pack_into('<H', unsupported, unsupported.index(signature) + offset, 99)
        cases = [
            ('wrong-single', [('README.md', SIMPLE)], 'file'),
            ('multiple-single', [('SKILL.md', SIMPLE), ('other.md', SIMPLE)], 'file'),
            ('wrong-zip-extension', [('skill.txt', b'not zip')], 'zip'),
            ('ordinary-folder', [('project/main.py', b'pass')], 'directory'),
            ('unrelated-in-folder', [('一/SKILL.md', SIMPLE), ('试卷.pdf', b'%PDF')], 'directory'),
            ('unrelated-in-zip', [('skill.zip', package([('一/SKILL.md', SIMPLE), ('试卷.pdf', b'%PDF')]))], 'zip'),
            ('empty-zip', [('skill.zip', package([]))], 'zip'),
            ('ordinary-zip', [('skill.zip', package([('README.md', SIMPLE)]))], 'zip'),
            ('broken-zip', [('skill.zip', b'PK\x03\x04broken')], 'zip'),
            ('truncated-zip', [('skill.zip', package([('SKILL.md', SIMPLE)])[:-12])], 'zip'),
            ('invalid-utf8-header', [('skill.zip', bytes(invalid_utf8))], 'zip'),
            ('encrypted', [('skill.zip', bytes(encrypted))], 'zip'),
            ('unsupported-compression', [('skill.zip', bytes(unsupported))], 'zip'),
            ('case-collision', [('s/SKILL.md', SIMPLE), ('s/A.txt', b'1'), ('s/a.txt', b'2')], 'directory'),
            ('nfkc-collision', [('s/SKILL.md', SIMPLE), ('s/Ａ.txt', b'1'), ('s/A.txt', b'2')], 'directory'),
            ('file-folder-collision', [('s/SKILL.md', SIMPLE), ('s/data', b'1'), ('s/data/a', b'2')], 'directory'),
            ('zip-duplicate-paths', [('skill.zip', package([('s/SKILL.md', SIMPLE), ('s/A.txt', b'1'), ('s/a.txt', b'2')]))], 'zip'),
        ]
        for label, files, mode in cases:
            with self.subTest(label=label), self.assertRaises(DeveloperError):
                await self.prepare(files, mode)
            self.assertEqual(await SkillImportBatch.all().count(), 0, label)
            self.assertEqual(self.staged_directories(), [], label)

    async def test_invalid_definition_matrix_cannot_create_drafts(self):
        cases = [b'', b'not yaml', b'---\nname: simple-skill\ndescription: Test', b'---\nname: simple-skill\ndescription: [\n---\nBody',
                 b'---\n- one\n---\nBody', b'---\nname: example\n---\nBody',
                 b'---\nname: simple-skill\ndescription: 123\n---\nBody', b'---\nname: simple-skill\ndescription: ""\n---\nBody',
                 b'---\nname: simple-skill\ndescription: Test\n---\n  ', b'---\nname: simple-skill\ndescription: &a Test\nother: *a\n---\nBody',
                 b'---\nname: simple-skill\ndescription: Test\nname: Invalid_Name\n---\nBody',
                 b'---\nname: simple-skill\ndescription: Test\ncompatibility: false\n---\nBody', b'\xff\xfeBad',
                 ('---\nname: simple-skill\ndescription: ' + 'x'*1025 + '\n---\nBody').encode(),
                 ('---\nname: simple-skill\ndescription: Test\n---\n' + 'x'*100001).encode()]
        for index, raw in enumerate(cases):
            with self.subTest(index=index):
                batch = await self.prepare([('SKILL.md', raw)], 'file')
                self.assertFalse(batch['items'][0]['valid'])
                self.assertTrue(batch['items'][0]['errors'])
                result = await self.service.confirm(self.selection(batch), self.user)
                self.assertEqual(result['items'][0]['status'], 'INVALID')
                self.assertEqual(await Skill.all().count(), 0)

    async def test_limits_at_boundary_and_overflow(self):
        limits = dict(import_limits(), max_file_bytes=120, max_batch_bytes=220, max_skill_bytes=60,
                      max_files=8, max_skills=2, max_skill_files=3)
        with patch('applications.wrq.agent.services.skill_import_service.import_limits', return_value=limits):
            file_boundary = await self.prepare([('SKILL.md', SIMPLE + b'x'*(120-len(SIMPLE)))], 'file')
            self.assertTrue(file_boundary['items'][0]['valid'])
            exact = await self.prepare([('s/SKILL.md', SIMPLE), ('s/one.bin', b'x'*60)])
            self.assertTrue(exact['items'][0]['valid'])
            per_skill = await self.prepare([('s/SKILL.md', SIMPLE), ('s/one.bin', b'x'*61)])
            self.assertFalse(per_skill['items'][0]['valid'])
            too_many = await self.prepare([('s/SKILL.md', SIMPLE), *[(f's/{i}.txt', b'x') for i in range(3)]])
            self.assertFalse(too_many['items'][0]['valid'])
            for files, mode in [([('SKILL.md', SIMPLE + b'x'*121)], 'file'),
                                ([('large.zip', b'x'*121)], 'zip'),
                                ([('s/SKILL.md', SIMPLE), ('s/a.bin', b'x'*100), ('s/b.bin', b'x'*100)], 'directory'),
                                ([(f'{i}/SKILL.md', SIMPLE) for i in range(3)], 'directory'),
                                ([('s/SKILL.md', SIMPLE), *[(f's/{i}', b'') for i in range(8)]], 'directory')]:
                with self.subTest(mode=mode, paths=[x[0] for x in files]), self.assertRaises(DeveloperError):
                    await self.prepare(files, mode)
        # Keep real small ZIP bytes, lower decompressed budgets independently.
        archive = package([('s/SKILL.md', SIMPLE), ('s/a.bin', b'x'*400)])
        for changes in [{'max_skill_bytes': 399}, {'max_file_bytes': 399}, {'max_batch_bytes': len(archive)+400}, {'max_files': 2}]:
            selected = dict(import_limits(), **changes)
            with patch('applications.wrq.agent.services.skill_import_service.import_limits', return_value=selected):
                if 'max_skill_bytes' in changes:
                    result = await self.prepare([('skill.zip', archive)], 'zip')
                    self.assertFalse(result['items'][0]['valid'])
                else:
                    with self.assertRaises(DeveloperError):
                        await self.prepare([('skill.zip', archive)], 'zip')

    async def test_unicode_extra_path_and_invalid_crc(self):
        import zlib
        info = zipfile.ZipInfo('legacy/SKILL.md')
        encoded = info.orig_filename.encode('cp437')
        value = b'\x01' + struct.pack('<I', zlib.crc32(encoded)) + '技能/SKILL.md'.encode('utf-8')
        info.extra = struct.pack('<HH', 0x7075, len(value)) + value
        self.assertEqual(zip_entry_path(info), '技能/SKILL.md')
        info.extra = info.extra[:5] + b'\x00\x00\x00\x00' + info.extra[9:]
        self.assertEqual(zip_entry_path(info), 'legacy/SKILL.md')

    async def test_confirm_invalid_catalog_and_account_retry(self):
        batch = await self.prepare([('SKILL.md', SIMPLE)], 'file')
        request = self.selection(batch)
        other = SimpleNamespace(username='other', id=2, alias='Other')
        with self.assertRaises(DeveloperError):
            await self.service.confirm(request, other)
        for changes in [{'class_id': 999}, {'application_paso': 'missing'}]:
            request.items[0] = request.items[0].model_copy(update=changes)
            result = await self.service.confirm(request, self.user)
            self.assertEqual(result['items'][0]['status'], 'FAILED')
            self.assertEqual(await Skill.all().count(), 0)
            request = self.selection(batch)
        result = await self.service.confirm(request, self.user)
        self.assertEqual(result['items'][0]['status'], 'SUCCEEDED')

    async def test_restart_import_updates_same_skill_without_inserting(self):
        batch = await self.prepare([('s/SKILL.md', RAW), ('s/data/config.json', b'{}')])
        result = await self.service.confirm(self.selection(batch, 'Original'), self.user)
        old_skill_id = result['items'][0]['skill_id']
        editable = await self.service.restart(batch['import_id'], self.user)
        self.assertEqual(editable['import_id'], batch['import_id'])
        self.assertEqual(editable['items'][0]['item_id'], result['items'][0]['item_id'])
        self.assertEqual(editable['items'][0]['status'], 'READY')
        self.assertEqual(editable['items'][0]['selection']['name'], 'Original')
        self.assertEqual(editable['items'][0]['skill_id'],old_skill_id)
        self.assertEqual(editable['items'][0]['attachments'], result['items'][0]['attachments'])
        self.assertEqual(await Skill.all().count(), 1)
        for name in ['Original', 'Renamed', 'Renamed again']:
            editable = await self.service.restart(batch['import_id'], self.user)
            request = self.selection(editable, name)
            imported = await self.service.confirm(request, self.user)
            self.assertEqual(imported['items'][0]['status'], 'SUCCEEDED', imported)
            self.assertEqual(imported['items'][0]['skill_id'], old_skill_id)
            self.assertEqual(await Skill.all().count(), 1)
            skill = await Skill.get(id=old_skill_id)
            revision = skill.current_revision
            self.assertEqual(skill.name, name)
            form = await SkillForm.get(skill_version_id=skill.current_version_id)
            self.assertEqual(form.description, 'Imported description')
            self.assertEqual(form.instructions, '# Steps\nRead [config](data/config.json).')
            self.assertEqual(await SkillResourceBinding.filter(skill_version_id=skill.current_version_id).count(),1)
            await asyncio.gather(self.service.confirm(request,self.user),self.service.confirm(request,self.user))
            self.assertEqual((await Skill.get(id=old_skill_id)).current_revision,revision)
        self.assertEqual(await SkillImportBatch.all().count(),1)

    async def test_restart_rejects_wrong_owner_expiry_and_changed_files(self):
        from applications.wrq.agent.models.agent_model import SkillImportItem
        batch = await self.prepare([('s/SKILL.md', RAW), ('s/data/config.json', b'{}')])
        with self.assertRaises(DeveloperError):
            await self.service.restart(batch['import_id'], SimpleNamespace(username='other'))
        item = await SkillImportItem.get(id=batch['items'][0]['item_id'])
        original_path = self.service.directory(batch['import_id']) / item.payload['attachments'][0]['storage']
        original_path.write_bytes(b'changed')
        with self.assertRaisesRegex(DeveloperError, '缺失或已改变'):
            await self.service.restart(batch['import_id'], self.user)
        self.assertEqual(await SkillImportBatch.all().count(), 1)
        self.assertEqual(len(self.staged_directories()), 1)
        await SkillImportBatch.filter(id=batch['import_id']).update(expires_at=now()-timedelta(seconds=1))
        with self.assertRaisesRegex(DeveloperError, '过期'):
            await self.service.restart(batch['import_id'], self.user)
        self.assertEqual(await SkillImportBatch.all().count(), 1)

    async def test_return_edit_rejects_stale_revision_and_preserves_latest_body(self):
        batch = await self.prepare([('SKILL.md', SIMPLE)], 'file')
        result = await self.service.confirm(self.selection(batch),self.user)
        skill_id = result['items'][0]['skill_id']
        editable = await self.service.restart(batch['import_id'],self.user)
        await self.service.crud.save(skill_id,self.user,DeveloperSkillForm(name='External',class_id=1,application_paso='app',
            description='Latest description',instructions='Latest body',resource_usage='See attachments',expected_revision=1))
        result = await self.service.confirm(self.selection(editable,'Stale'),self.user)
        self.assertEqual(result['items'][0]['status'],'FAILED')
        self.assertIn('已被修改',result['items'][0]['errors'][0])
        self.assertEqual((await Skill.get(id=skill_id)).name,'External')
        editable = await self.service.restart(batch['import_id'],self.user)
        result = await self.service.confirm(self.selection(editable,'Updated'),self.user)
        self.assertEqual(result['items'][0]['status'],'SUCCEEDED',result)
        skill = await Skill.get(id=skill_id)
        form = await SkillForm.get(skill_version_id=skill.current_version_id)
        self.assertEqual(form.description,'Latest description')
        self.assertEqual(form.instructions,'Latest body')
        self.assertEqual(await Skill.all().count(),1)

    async def test_reselect_files_updates_original_skill_and_attachment_content(self):
        batch = await self.prepare([('s/SKILL.md', RAW),('s/data/config.json',b'{}')])
        result = await self.service.confirm(self.selection(batch),self.user)
        skill_id = result['items'][0]['skill_id']
        editable = await self.service.restart(batch['import_id'],self.user)
        replacement = await self.prepare([('new/SKILL.md',b'---\nname: simple-skill\ndescription: Replaced\n---\nNew body'),('new/file.txt',b'new attachment')],replaces_import_id=editable['import_id'])
        self.assertEqual(replacement['items'][0]['skill_id'],skill_id)
        result = await self.service.confirm(self.selection(replacement),self.user)
        self.assertEqual(result['items'][0]['status'],'SUCCEEDED',result)
        self.assertEqual(result['items'][0]['skill_id'],skill_id)
        skill = await Skill.get(id=skill_id)
        form = await SkillForm.get(skill_version_id=skill.current_version_id)
        self.assertEqual(form.description,'Replaced')
        self.assertEqual(form.instructions,'New body')
        bindings = await SkillResourceBinding.filter(skill_version_id=skill.current_version_id)
        self.assertEqual([row.relative_path for row in bindings],['file.txt'])
        source = await Source.get(id=bindings[0].file_id)
        self.assertEqual(Path(source.storage_key).read_bytes(),b'new attachment')
        self.assertEqual(await Skill.all().count(),1)
        await self.service.crud.save(skill_id,self.user,DeveloperSkillForm(name='Latest',class_id=1,application_paso='app',
            description='External latest',instructions='External body',resource_usage='See attachments',expected_revision=skill.current_revision))
        editable=await self.service.restart(replacement['import_id'],self.user)
        saved=await self.service.confirm(self.selection(editable,'Last name'),self.user)
        self.assertEqual(saved['items'][0]['status'],'SUCCEEDED',saved)
        skill=await Skill.get(id=skill_id)
        self.assertEqual((await SkillForm.get(skill_version_id=skill.current_version_id)).description,'External latest')
        self.assertEqual(await Skill.all().count(),1)

    async def test_return_edit_blocks_name_conflict_deleted_or_published_skill(self):
        first = await self.prepare([('SKILL.md',SIMPLE)],'file')
        imported = await self.service.confirm(self.selection(first,'First'),self.user)
        skill_id = imported['items'][0]['skill_id']
        second = await self.prepare([('SKILL.md',SIMPLE)],'file')
        await self.service.confirm(self.selection(second,'Second'),self.user)
        editable = await self.service.restart(first['import_id'],self.user)
        result = await self.service.confirm(self.selection(editable,'Second'),self.user)
        self.assertEqual(result['items'][0]['status'],'FAILED')
        self.assertEqual((await Skill.get(id=skill_id)).name,'First')
        self.assertEqual(await Skill.all().count(),2)
        await Skill.filter(id=skill_id).update(display_status='ONLINE')
        with self.assertRaises(DeveloperError):
            await self.service.restart(first['import_id'],self.user)
        await Skill.filter(id=skill_id).update(display_status='DRAFT',state=1)
        result = await self.service.confirm(self.selection(editable,'Deleted'),self.user)
        self.assertEqual(result['items'][0]['status'],'FAILED')
        self.assertEqual(await Skill.all().count(),2)

    async def test_name_check_before_import_and_excluding_current_skill(self):
        first = await self.prepare([('SKILL.md',SIMPLE)],'file')
        await self.service.confirm(self.selection(first,'Existing'),self.user)
        second = await self.prepare([('one/SKILL.md',SIMPLE),('two/SKILL.md',SIMPLE)])
        def check(batch, names):
            return ImportNameCheck(import_id=batch['import_id'],items=[{'item_id':item['item_id'],'name':name} for item,name in zip(batch['items'],names)])
        result = await self.service.check_names(check(second,['Existing','Unique']),self.user)
        self.assertFalse(result['valid'])
        self.assertEqual(set(result['errors']),{second['items'][0]['item_id']})
        result = await self.service.check_names(check(second,['Same','ＳＡＭＥ']),self.user)
        self.assertEqual(len(result['errors']),2)
        self.assertTrue((await self.service.check_names(check(second,['First new','Second new']),self.user))['valid'])
        self.assertEqual(await Skill.all().count(),1)
        editable = await self.service.restart(first['import_id'],self.user)
        self.assertTrue((await self.service.check_names(check(editable,['Existing']),self.user))['valid'])
        with self.assertRaises(DeveloperError):
            await self.service.check_names(check(editable,['Existing']),SimpleNamespace(username='other'))

    async def test_reselected_multiple_skills_keep_ids_and_reject_ambiguous_mapping(self):
        batch = await self.prepare([('one/SKILL.md',SIMPLE),('two/SKILL.md',SIMPLE)])
        for index, item in enumerate(batch['items']):
            await self.service.confirm(ImportConfirm(import_id=batch['import_id'],items=[{'item_id':item['item_id'],'name':f'Skill {index}','class_id':1,'application_paso':'app'}]),self.user)
        editable = await self.service.restart(batch['import_id'],self.user)
        identities = {item['root_path']:item['skill_id'] for item in editable['items']}
        replacement = await self.prepare([('two/SKILL.md',SIMPLE),('one/SKILL.md',SIMPLE)],replaces_import_id=batch['import_id'])
        self.assertEqual({item['root_path']:item['skill_id'] for item in replacement['items']},identities)
        request = ImportConfirm(import_id=replacement['import_id'],items=[{**item['selection'], 'item_id':item['item_id']} for item in replacement['items']])
        result=await self.service.confirm(request,self.user)
        self.assertTrue(all(item['status']=='SUCCEEDED' for item in result['items']),result)
        self.assertEqual(await Skill.all().count(),2)
        for files in [[('single/SKILL.md',SIMPLE)],[('different/SKILL.md',SIMPLE),('unknown/SKILL.md',SIMPLE)]]:
            with self.assertRaises(DeveloperError):
                await self.prepare(files,replaces_import_id=batch['import_id'])

    async def test_selected_zip_roots_allow_partial_success_and_exclude_removed_items(self):
        content=package([('合法技能/SKILL.md',SIMPLE),('合法技能/附件.txt',b'attachment'),
                         ('无效技能/SKILL.md',b'not a skill'),('其他.txt',b'unrelated')])
        good=await self.prepare([('合集.zip',content)],'zip',selected_root='合法技能')
        self.assertEqual(len(good['items']),1)
        self.assertEqual(good['items'][0]['root_path'],'合法技能')
        imported=await self.service.confirm(self.selection(good),self.user)
        self.assertEqual(imported['items'][0]['status'],'SUCCEEDED')
        self.assertEqual(imported['items'][0]['revision'],1)
        bad=await self.prepare([('合集.zip',content)],'zip',selected_root='无效技能')
        self.assertFalse(bad['items'][0]['valid'])
        self.assertTrue(bad['items'][0]['errors'])
        with self.assertRaises(DeveloperError):
            await self.prepare([('合集.zip',content)],'zip',selected_root='不存在')
        self.assertEqual(await Skill.all().count(),1)

    async def test_selected_zip_root_never_extracts_removed_unsafe_or_lossy_paths(self):
        content=package([('正常/SKILL.md',SIMPLE),('损坏\ufffd/SKILL.md',SIMPLE),('../outside.txt',b'unsafe')])
        batch=await self.prepare([('合集.zip',content)],'zip',selected_root='正常')
        self.assertTrue(batch['items'][0]['valid'])
        self.assertEqual(batch['items'][0]['attachments'],[])
        with self.assertRaises(DeveloperError):
            await self.prepare([('合集.zip',content)],'zip',selected_root='损坏\ufffd')
        self.assertFalse((self.root/'outside.txt').exists())

    async def test_nested_selected_zip_replacement_updates_same_skill(self):
        inner=package([('技能/SKILL.md',SIMPLE),('技能/附件.txt',b'old')])
        content=package([('inner.zip',inner),('sibling/SKILL.md',SIMPLE)])
        batch=await self.prepare([('合集.zip',content)],'zip',selected_root='inner.zip/技能')
        original=await self.service.confirm(self.selection(batch),self.user)
        skill_id=original['items'][0]['skill_id']
        replacement=await self.prepare([('合集.zip',package([('inner.zip',package([('技能/SKILL.md',SIMPLE),('技能/附件.txt',b'new')]))]))],
            'zip',replaces_import_id=batch['import_id'],selected_root='inner.zip/技能')
        saved=await self.service.confirm(self.selection(replacement),self.user)
        self.assertEqual(saved['items'][0]['status'],'SUCCEEDED',saved)
        self.assertEqual(saved['items'][0]['skill_id'],skill_id)
        self.assertEqual(saved['items'][0]['revision'],2)
        self.assertEqual(await Skill.all().count(),1)

    async def test_tmp_stage_extracts_without_any_database_writes_until_confirm(self):
        batch=await self.prepare([('s/SKILL.md',RAW),('s/data/config.json',b'{}')],defer_persistence=True)
        self.assertTrue(batch['items'][0]['valid'])
        self.assertTrue((self.service.directory(batch['import_id'])/'stage.json').is_file())
        for model in [SkillImportBatch,Skill,SkillForm,Source]: self.assertEqual(await model.all().count(),0)
        from applications.wrq.agent.models.agent_model import SkillImportItem
        self.assertEqual(await SkillImportItem.all().count(),0)
        self.assertFalse((self.root/'imports').exists())
        self.assertFalse((self.root/'definitions').exists())
        check=ImportNameCheck(import_id=batch['import_id'],items=[{'item_id':batch['items'][0]['item_id'],'name':'Ready'}])
        self.assertTrue((await self.service.check_names(check,self.user))['valid'])
        self.assertEqual(await SkillImportBatch.all().count(),0)
        result=await self.service.confirm(self.selection(batch),self.user)
        self.assertEqual(result['items'][0]['status'],'SUCCEEDED',result)
        self.assertEqual(await Skill.all().count(),1)
        self.assertEqual(await SkillImportBatch.all().count(),1)
        skill_id=result['items'][0]['skill_id']
        # Removing tmp files cannot delete or duplicate the imported skill.
        await self.service.discard(batch['import_id'],self.user)
        self.assertFalse(self.service.directory(batch['import_id']).exists())
        await self.service.restart(batch['import_id'],self.user)
        edited=await self.service.confirm(self.selection(await self.service.status(batch['import_id'],self.user),'Edited'),self.user)
        self.assertEqual(edited['items'][0]['skill_id'],skill_id)
        self.assertEqual(edited['items'][0]['status'],'SUCCEEDED',edited)
        self.assertEqual(await Skill.all().count(),1)
        replaced=await self.prepare([('SKILL.md',SIMPLE)],'file',replaces_import_id=batch['import_id'],defer_persistence=True)
        self.assertEqual(replaced['items'][0]['revision'],2)
        self.assertEqual(await Skill.all().count(),1)
        saved=await self.service.confirm(self.selection(replaced,'Replaced'),self.user)
        self.assertEqual(saved['items'][0]['status'],'SUCCEEDED',saved)
        self.assertEqual(saved['items'][0]['skill_id'],skill_id)
        self.assertEqual(saved['items'][0]['revision'],3)
        self.assertEqual(await Skill.all().count(),1)

    async def test_tmp_stage_partial_valid_invalid_rejected_and_owner_isolated(self):
        batch=await self.prepare([('one/SKILL.md',SIMPLE),('two/SKILL.md',b'bad')],defer_persistence=True)
        self.assertEqual(sum(item['valid'] for item in batch['items']),1)
        self.assertEqual(len(list(self.service.directory(batch['import_id']).iterdir())),2) # accepted definition + stage.json only
        self.assertEqual(await SkillImportBatch.all().count(),0)
        other=SimpleNamespace(username='other')
        for operation in [self.service.status,self.service.discard]:
            with self.assertRaises(DeveloperError): await operation(batch['import_id'],other)
        with self.assertRaises(DeveloperError): await self.service.confirm(self.selection(batch),other)
        self.assertEqual(await Skill.all().count(),0)
        bad=await self.prepare([('SKILL.md',b'not a skill')],'file',defer_persistence=True)
        self.assertFalse(bad['items'][0]['valid'])
        self.assertFalse(self.service.directory(bad['import_id']).exists())
        valid=next(item for item in batch['items'] if item['valid'])
        request=ImportConfirm(import_id=batch['import_id'],items=[{'item_id':valid['item_id'],'name':'Only valid','class_id':1,'application_paso':'app'}])
        result=await self.service.confirm(request,self.user)
        self.assertEqual(sum(item['status']=='SUCCEEDED' for item in result['items']),1)
        self.assertEqual(await Skill.all().count(),1)

    async def test_tmp_expiry_pressure_active_protection_and_permanent_files(self):
        first=await self.prepare([('SKILL.md',SIMPLE)],'file',defer_persistence=True)
        second=await self.prepare([('SKILL.md',SIMPLE)],'file',defer_persistence=True)
        first_dir=self.service.directory(first['import_id']);second_dir=self.service.directory(second['import_id'])
        (first_dir/'padding').write_bytes(b'x'*1024*1024)
        (second_dir/'padding').write_bytes(b'x'*1024*1024)
        os.utime(first_dir,(time.time()-100,time.time()-100))
        permanent=self.root/'sources'/'keep.txt';permanent.parent.mkdir();permanent.write_bytes(b'permanent')
        with patch.object(PROJECT_CONFIG,'SKILL_IMPORT_TMP_MAX_BYTES',1536*1024),self.service.temp.try_lock(first['import_id']) as acquired:
            self.assertTrue(acquired)
            await self.service.cleanup_expired()
            self.assertTrue(first_dir.exists());self.assertFalse(second_dir.exists())
        self.assertEqual(permanent.read_bytes(),b'permanent')
        with patch.object(PROJECT_CONFIG,'SKILL_IMPORT_TMP_MAX_BYTES',1024),self.service.temp.try_lock(first['import_id']):
            with self.assertRaisesRegex(DeveloperError,'空间不足'): await self.service.cleanup_expired()
        stage=json.loads((first_dir/'stage.json').read_text(encoding='utf-8'));stage['expires_at']=time.time()-1
        (first_dir/'stage.json').write_text(json.dumps(stage),encoding='utf-8')
        await self.service.cleanup_expired()
        self.assertFalse(first_dir.exists());self.assertEqual(permanent.read_bytes(),b'permanent')
        with self.assertRaisesRegex(DeveloperError,'清理|过期'): await self.service.confirm(self.selection(first),self.user)
        self.assertEqual(await Skill.all().count(),0)

    async def test_tmp_cleaner_runs_without_upload_and_global_lock_recovers(self):
        from applications.wrq.agent.services import skill_import_cleanup
        from applications.wrq.agent.services.skill_import_temp import CAPACITY_LOCK
        event=asyncio.Event()
        async def cleaned(): event.set()
        with patch.object(skill_import_cleanup,'SkillImportService',return_value=SimpleNamespace(cleanup_expired=cleaned)):
            task=asyncio.create_task(skill_import_cleanup.cleanup_loop())
            await asyncio.wait_for(event.wait(),1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        self.service.temp.ensure_root()
        lock=self.service.staging/'.locks'/CAPACITY_LOCK
        lock.write_text('crashed');old=time.time()-25*3600;os.utime(lock,(old,old))
        async with self.service.temp.lock(CAPACITY_LOCK): self.assertTrue(lock.exists())
        self.assertFalse(lock.exists())
        lock.write_text('2147483000:worker-crashed')
        async with self.service.temp.lock(CAPACITY_LOCK): self.assertTrue(lock.exists())
        self.assertFalse(lock.exists())

    async def test_default_staging_uses_system_tmp_not_artifact_root(self):
        with patch.object(PROJECT_CONFIG,'SKILL_IMPORT_TMP_DIR',''):
            service=SkillImportService()
            base=Path('/tmp') if os.name!='nt' else Path(tempfile.gettempdir())
            self.assertEqual(service.staging,(base/'keenrobot-skill-import').resolve())
            self.assertFalse(service.staging.is_relative_to(service.root))
        for bad in [str(Path(tempfile.gettempdir()).resolve()),str(self.root/'imports')]:
            with patch.object(PROJECT_CONFIG,'SKILL_IMPORT_TMP_DIR',bad),self.assertRaises(DeveloperError):
                SkillImportService()

    async def test_http_tmp_stage_name_check_then_confirm_and_discard(self):
        import httpx
        from fastapi import FastAPI
        from applications.wrq.auth import AuthControl
        from applications.wrq.agent.views import skill_import_view
        app=FastAPI();app.include_router(skill_import_view.skill_import,prefix='/skills')
        app.dependency_overrides[AuthControl.is_authed]=lambda:self.user
        with patch.object(skill_import_view,'service',self.service):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                response=await client.post('/skills/import/stage',data={'manifest':json.dumps({'upload_mode':'file','files':[{'index':0,'path':'SKILL.md'}]})},files=[('files',('SKILL.md',SIMPLE))])
                self.assertEqual(response.status_code,200,response.text)
                batch=response.json()['data']
                self.assertEqual(await SkillImportBatch.all().count(),0)
                self.assertEqual(await Skill.all().count(),0)
                response=await client.post('/skills/import/check-names',json={'import_id':batch['import_id'],'items':[{'item_id':batch['items'][0]['item_id'],'name':'Imported'}]})
                self.assertTrue(response.json()['data']['valid'])
                self.assertEqual(await SkillImportBatch.all().count(),0)
                response=await client.post('/skills/import/confirm',json=self.selection(batch).model_dump())
                self.assertEqual(response.json()['data']['items'][0]['status'],'SUCCEEDED',response.text)
                response=await client.post('/skills/import/discard',json={'import_id':batch['import_id']})
                self.assertTrue(response.json()['data']['removed'])
                self.assertEqual(await Skill.all().count(),1)
                self.assertFalse(self.service.directory(batch['import_id']).exists())

    async def test_tmp_low_disk_returns_clear_error_without_deleting_unrelated_files(self):
        self.service.temp.ensure_root()
        unrelated=self.service.staging/'not-a-batch';unrelated.mkdir();(unrelated/'keep').write_text('keep')
        with patch('applications.wrq.agent.services.skill_import_temp.shutil.disk_usage',return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(DeveloperError,'空间不足'):
                await self.service.cleanup_expired()
        self.assertEqual((unrelated/'keep').read_text(),'keep')


if __name__ == '__main__':
    unittest.main()
