"""Application-directory failures must not hide the read-only skill catalog."""
import json
import time
import unittest
from unittest.mock import AsyncMock, patch
import httpx
from tortoise import Tortoise
from configure import PROJECT_CONFIG
from applications.wrq import platform_catalog
from applications.wrq.agent.models.agent_model import DeveloperSkillClass, TestStage as Stage
from applications.wrq.agent.services.skill_catalog_service import SkillCatalogService


class CatalogApplicationFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models':[
            'applications.wrq.agent.models.agent_model', 'applications.user.models.user_model']})
        await Tortoise.generate_schemas()
        await Stage.create(id=1, code='design', name='测试设计')
        await DeveloperSkillClass.create(id=1, name='已发布大类', test_stage_id=1,
            publication_status='PUBLISHED', published_revision=1)
        self.patches = [
            patch.object(PROJECT_CONFIG, 'APPLICATION_CATALOG_MODE', 'remote'),
            patch.object(PROJECT_CONFIG, 'APPLICATION_CATALOG_URL', 'http://catalog.example/apps'),
            patch.object(platform_catalog, '_cache_key', None),
            patch.object(platform_catalog, '_cache_rows', []),
            patch.object(platform_catalog, '_expires_at', 0),
            patch.object(PROJECT_CONFIG, 'APPLICATION_CATALOG_CACHE_SECONDS', 3600),
        ]
        self.redis_data = {}
        self.redis_ttls = {}
        self.redis = AsyncMock()
        self.redis.__aenter__.return_value = self.redis
        self.redis.get.side_effect = lambda key: self.redis_data.get(key)
        async def store(key, value, *, ex):
            self.redis_data[key] = value
            self.redis_ttls[key] = ex
        self.redis.set.side_effect = store
        self.patches.append(patch.object(platform_catalog, '_redis_client', return_value=self.redis))
        for item in self.patches:
            item.start()

    async def asyncTearDown(self):
        for item in reversed(self.patches):
            item.stop()
        await Tortoise.close_connections()

    def cache(self):
        self.redis_data[platform_catalog._redis_key(platform_catalog._key())] = json.dumps({
            'fetched_at':time.time() - 61,
            'rows':[{'id':'app', 'paso':'app', 'name':'已有应用'}]})

    async def test_timeout_without_cache_keeps_classes_and_stages(self):
        with patch('applications.wrq.agent.services.skill_catalog_service.application_options',
                   AsyncMock(side_effect=httpx.ReadTimeout('timeout'))):
            result = await SkillCatalogService().metadata()
        self.assertEqual(result['applications_status'], 'unavailable')
        self.assertEqual(result['applications'], [])
        self.assertEqual(result['skill_classes'][0]['id'], 1)
        self.assertEqual(result['test_stages'][0]['id'], 1)
        self.assertEqual(result['filter_relations'], [{'class_id':1, 'maintainer':''}])
        self.assertIn('暂不可用', result['applications_message'])

    async def test_invalid_response_uses_cache_without_extending_expiry(self):
        self.cache()
        with patch('applications.wrq.agent.services.skill_catalog_service.application_options',
                   AsyncMock(side_effect=ValueError('invalid response'))):
            result = await SkillCatalogService().metadata()
        self.assertEqual(result['applications_status'], 'cached')
        self.assertEqual([row['id'] for row in result['applications']], ['*', 'app'])
        result['applications'][1]['name'] = 'changed by caller'
        self.assertEqual(platform_catalog._cache_rows[0]['name'], '已有应用')
        self.assertGreater(platform_catalog._expires_at, time.monotonic())
        self.redis.set.assert_not_awaited()

    async def test_different_directory_cache_is_never_used(self):
        self.cache()
        with patch.object(PROJECT_CONFIG, 'APPLICATION_CATALOG_URL', 'http://other.example/apps'):
            with patch('applications.wrq.agent.services.skill_catalog_service.application_options',
                       AsyncMock(side_effect=httpx.ConnectError('unreachable'))):
                result = await SkillCatalogService().metadata()
        self.assertEqual(result['applications_status'], 'unavailable')
        self.assertEqual(result['applications'], [])

    async def test_retry_restores_live_options(self):
        with patch('applications.wrq.agent.services.skill_catalog_service.application_options',
                   AsyncMock(side_effect=[httpx.ReadTimeout('timeout'), [{'id':'new', 'name':'新应用'}]])):
            failed = await SkillCatalogService().metadata()
            recovered = await SkillCatalogService().metadata()
        self.assertEqual(failed['applications_status'], 'unavailable')
        self.assertEqual(recovered['applications_status'], 'ready')
        self.assertEqual(recovered['applications_message'], '')
        self.assertEqual(recovered['applications'][0]['id'], 'new')

    async def test_strict_validation_still_rejects_unreachable_directory(self):
        self.cache()
        key = platform_catalog._redis_key(platform_catalog._key())
        sample = json.loads(self.redis_data[key]); sample['fetched_at'] = time.time() - 3601
        self.redis_data[key] = json.dumps(sample)
        with patch.object(platform_catalog.httpx, 'AsyncClient') as client_type:
            client = client_type.return_value.__aenter__.return_value
            client.post = AsyncMock(side_effect=httpx.ReadTimeout('timeout'))
            with self.assertRaises(httpx.ReadTimeout):
                await platform_catalog.validate_application_async('app')
        self.assertEqual(platform_catalog._expires_at, 0)

    async def test_success_refreshes_shared_rows_and_ttl_for_another_worker(self):
        payload = {'retCd':'000000', 'data':[{'subApplicationIdentify':'new', 'subApplicationName':'新应用'}]}
        response = httpx.Response(200, json=payload, request=httpx.Request('POST', PROJECT_CONFIG.APPLICATION_CATALOG_URL))
        with patch.object(platform_catalog.httpx, 'AsyncClient') as client_type:
            client = client_type.return_value.__aenter__.return_value
            client.post = AsyncMock(return_value=response)
            await platform_catalog.application_catalog()
            key = platform_catalog._redis_key(platform_catalog._key())
            self.assertEqual(self.redis_ttls[key], 3600)
            sample = json.loads(self.redis_data[key])
            self.assertEqual(sample['rows'][0]['id'], 'new')
            self.assertLess(abs(time.time() - sample['fetched_at']), 5)
            # Simulate a new process: no local rows, but the same shared Redis data.
            platform_catalog._cache_key, platform_catalog._cache_rows = None, []
            platform_catalog._expires_at = 0
            rows = await platform_catalog.application_catalog()
            self.assertEqual(rows[0]['id'], 'new')
            client.post.assert_awaited_once()
            self.redis.set.assert_awaited_once()  # Cache hits do not extend TTL.
            # After freshness expires, a successful upstream refresh resets data and TTL.
            sample['fetched_at'] = time.time() - 3601
            self.redis_data[key] = json.dumps(sample)
            platform_catalog._expires_at = 0
            refreshed = await platform_catalog.application_catalog()
            self.assertEqual(refreshed[0]['id'], 'new')
            self.assertEqual(client.post.await_count, 2)
            self.assertEqual(self.redis.set.await_count, 2)
            self.assertEqual(self.redis_ttls[key], 3600)
            self.assertGreater(json.loads(self.redis_data[key])['fetched_at'], sample['fetched_at'])

    async def test_expired_backup_is_not_returned_or_renewed(self):
        self.cache()
        key = platform_catalog._redis_key(platform_catalog._key())
        sample = json.loads(self.redis_data[key])
        sample['fetched_at'] = time.time() - 3601
        self.redis_data[key] = json.dumps(sample)
        self.assertIsNone(await platform_catalog.cached_application_catalog())
        self.redis.set.assert_not_awaited()

    async def test_explicit_retry_bypasses_valid_cache_and_resets_one_hour_ttl(self):
        self.cache()
        key = platform_catalog._redis_key(platform_catalog._key())
        before = json.loads(self.redis_data[key])['fetched_at']
        response = httpx.Response(200, json={'retCd':'000000', 'data':[
            {'subApplicationIdentify':'updated', 'subApplicationName':'更新后的应用'}]},
            request=httpx.Request('POST', PROJECT_CONFIG.APPLICATION_CATALOG_URL))
        with patch.object(platform_catalog.httpx, 'AsyncClient') as client_type:
            client_type.return_value.__aenter__.return_value.post = AsyncMock(return_value=response)
            result = await platform_catalog.application_catalog_display(force_refresh=True)
        self.assertEqual(result['applications_status'], 'ready')
        self.assertEqual(result['applications'][0]['id'], 'updated')
        self.assertEqual(self.redis_ttls[key], 3600)
        self.assertGreater(json.loads(self.redis_data[key])['fetched_at'], before)

    async def test_developer_metadata_survives_application_failure(self):
        from applications.wrq.agent.services.developer_skill_crud import DeveloperSkillCrud
        with patch('applications.wrq.agent.services.developer_service_v2.application_options',
                   AsyncMock(side_effect=httpx.ReadTimeout('timeout'))):
            result = await DeveloperSkillCrud().metadata()
        self.assertEqual(result['applications_status'], 'unavailable')
        self.assertEqual(result['applications_message'], '应用列表暂不可用')
        self.assertEqual(result['skill_classes'][0]['id'], 1)
        self.assertEqual(result['test_stages'][0]['id'], 1)
        self.assertIn('resource_categories', result)

    async def test_knowledge_metadata_keeps_tags_when_application_query_fails(self):
        from applications.knowledge_base.views.platform_view import form_metadata
        with patch('applications.knowledge_base.views.platform_view.load_applications',
                   AsyncMock(side_effect=httpx.ReadTimeout('timeout'))), patch(
                   'applications.knowledge_base.services.tag_catalog.tag_options',
                   AsyncMock(return_value=[{'id':1,'name':'业务标签'}])):
            response = await form_metadata(current_user=None)
        result = json.loads(response.body)['data']
        self.assertEqual(result['applications_status'], 'unavailable')
        self.assertEqual(result['tags'][0]['name'], '业务标签')

    async def test_refresh_endpoint_uses_query_parameter_and_keeps_authentication(self):
        from fastapi import FastAPI
        from types import SimpleNamespace
        from applications.wrq.auth import AuthControl
        from applications.wrq.agent.views.skill_catalog_view import skill_catalog
        app = FastAPI()
        app.include_router(skill_catalog, prefix='/skills')
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            response = await client.get('/skills/catalog/get-applications?refresh=true')
            self.assertNotEqual(response.status_code, 200)
            app.dependency_overrides[AuthControl.is_authed] = lambda: SimpleNamespace(id=1, username='user')
            with patch('applications.wrq.agent.views.skill_catalog_view.application_catalog_display',
                       AsyncMock(return_value={'applications':[], 'applications_status':'unavailable',
                                              'applications_message':'应用列表暂不可用'})) as display:
                response = await client.get('/skills/catalog/get-applications?refresh=true')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['data']['applications_status'], 'unavailable')
                display.assert_awaited_once_with(include_all=True, force_refresh=True)

    async def test_failed_refresh_keeps_shared_data_and_ttl_unchanged(self):
        self.cache()
        original = dict(self.redis_data)
        with patch.object(platform_catalog.httpx, 'AsyncClient') as client_type:
            client_type.return_value.__aenter__.return_value.post = AsyncMock(side_effect=httpx.ReadTimeout('timeout'))
            result = await platform_catalog.application_catalog_display(include_all=True, force_refresh=True)
        self.assertEqual(result['applications_status'], 'cached')
        self.assertEqual(self.redis_data, original)
        self.redis.set.assert_not_awaited()

    async def test_redis_failure_does_not_block_successful_upstream_query(self):
        self.redis.get.side_effect = platform_catalog.RedisError('offline')
        self.redis.set.side_effect = platform_catalog.RedisError('offline')
        response = httpx.Response(200, json={'retCd':'000000', 'data':[
            {'subApplicationIdentify':'app', 'subApplicationName':'应用'}]},
            request=httpx.Request('POST', PROJECT_CONFIG.APPLICATION_CATALOG_URL))
        with patch.object(platform_catalog.httpx, 'AsyncClient') as client_type:
            client_type.return_value.__aenter__.return_value.post = AsyncMock(return_value=response)
            rows = await platform_catalog.application_catalog()
        self.assertEqual(rows[0]['id'], 'app')
        self.assertEqual(platform_catalog.applications(), ['app'])
