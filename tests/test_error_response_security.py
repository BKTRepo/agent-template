"""Local ASGI regression tests for scanner-reported reflected paths."""
import contextlib
import io
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException as FastAPIHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from core.initializations.app_initialization import register_exceptions
from core.middlewares.auth_middleware import auth_middleware
from core.middlewares.request_context_middleware import request_context_middleware
from core.responses import SuccessResponse
from enums import Code


# Report entries are counted separately even when they share the same API path.
# Entry 11 has a visible response but no readable query string in the screenshots.
REPORT_CASES = (
    (1, 'GET', '/api/assets/list', {'page': '1', 'search': '', 'sort': 'desc'}),
    (2, 'GET', '/api/assets/overview', {}),
    (3, 'GET', '/chat/conversation/list', {'offset': '0', 'limit': '100'}),
    (4, 'GET', '/knowledge-bases/get-form-metadata', {}),
    (5, 'GET', '/overview/cumulative-summary', {}),
    (6, 'GET', '/overview/period-summary', {'start_date': '2026-12-01', 'end_date': '2026-12-21'}),
    (7, 'GET', '/skills/catalog/get-applications', {}),
    (8, 'GET', '/skills/catalog/get-metadata', {}),
    (9, 'GET', '/skills/catalog/list-skills', {'page': '1', 'page_size': '10', 'online_only': 'true', 'class_id': '1'}),
    (10, 'GET', '/skills/catalog/list-skills', {'page': '1', 'page_size': '10', 'online_only': 'true', 'class_id': '2'}),
    (11, 'GET', '/skills/catalog/list-skills', {}),
    (12, 'GET', '/skills/catalog/list-skills', {'page': '1', 'page_size': '10', 'online_only': 'true', 'class_id': '6'}),
    (13, 'GET', '/skills/classes/get-metadata', {}),
    (14, 'GET', '/skills/classes/list', {'page': '1', 'page_size': '10'}),
    (15, 'GET', '/skills/developer/get-form-metadata', {}),
    (16, 'GET', '/skills/developer/get-knowledge-update-summary', {}),
    (17, 'GET', '/skills/developer/list-skills', {'page': '1', 'page_size': '10'}),
    (18, 'POST', '/base/auth/userinfo', {}),
)


class ErrorResponseSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        register_exceptions(app)
        # Exercise authenticated requests without using report credentials or a real DB.
        app.add_middleware(BaseHTTPMiddleware, dispatch=auth_middleware)
        app.add_middleware(BaseHTTPMiddleware, dispatch=request_context_middleware)
        auth = patch('core.middlewares.auth_middleware.AuthControl.is_authed', new=AsyncMock())
        self.auth = auth.start()
        self.addCleanup(auth.stop)

        @app.get('/skills/catalog/list-skills')
        async def catalog(name: str = ''):
            return SuccessResponse(data={'name': name})

        @app.post('/base/auth/userinfo')
        async def userinfo():
            return SuccessResponse(data={'username': 'test-user'})

        @app.get('/test/explicit-not-found')
        async def explicit_not_found():
            raise FastAPIHTTPException(404, detail='<scan-marker>internal detail</scan-marker>')

        @app.get('/test/server-error')
        async def server_error():
            raise RuntimeError('private-stack-marker <scan-marker>')

        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app),
                                       base_url='http://test', headers={'token': 'local-test-token'})
        self.addAsyncCleanup(self.client.aclose)

    def assert_private_error(self, response, status_code):
        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response.headers['content-type'], 'application/json')
        self.assertEqual(response.headers.get('x-content-type-options'), 'nosniff')
        self.assertEqual(response.headers.get('cache-control'), 'no-store')
        self.assertTrue(response.headers.get('x-span-id'))
        self.assertEqual(response.json()['status'], 'failure')
        self.assertIsNone(response.json()['data'])
        self.assertIsNone(response.json()['total'])

    async def test_encoded_and_double_encoded_variants_use_identical_response(self):
        markers = ('%3Cscan-marker%3E', '%253Cscan-marker%253E',
                   '%3Csvg%2Fonload%3Dalert%281%29%3E', '%22%3E%3Cscan-marker%3E')
        expected = None
        for marker in markers:
            with self.subTest(marker=marker):
                response = await self.client.get('/skills/catalog/list-skills/scan/' + marker,
                                                 params={'class_id': '1', 'name': 'scan-query-marker'})
                self.assert_private_error(response, 404)
                self.assertNotIn('scan-query-marker', response.text)
                expected = response.content if expected is None else expected
                self.assertEqual(response.content, expected)

    async def test_plain_missing_path_is_not_disclosed(self):
        response = await self.client.get('/unregistered/internal-directory')
        self.assert_private_error(response, 404)
        self.assertNotIn('internal-directory', response.text)

    async def test_explicit_404_detail_is_not_disclosed(self):
        response = await self.client.get('/test/explicit-not-found')
        self.assert_private_error(response, 404)
        self.assertNotIn('internal detail', response.text)
        self.assertNotIn('scan-marker', response.text)

    async def test_unhandled_error_keeps_traceback_out_of_response(self):
        with contextlib.redirect_stdout(io.StringIO()) as server_log:
            response = await self.client.get('/test/server-error')
        self.assert_private_error(response, 500)
        self.assertEqual(response.json()['code'], Code.CODE999.value)
        self.assertEqual(response.json()['message'], '服务器发生未知错误，请稍后重试')
        self.assertNotIn('Traceback', response.text)
        self.assertNotIn('private-stack-marker', response.text)
        self.assertNotIn('scan-marker', response.text)
        self.assertIn('private-stack-marker', server_log.getvalue())

    async def test_valid_query_and_userinfo_remain_available(self):
        response = await self.client.get('/skills/catalog/list-skills', params={'name': '贷款测试'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data'], {'name': '贷款测试'})
        response = await self.client.post('/base/auth/userinfo', json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data'], {'username': 'test-user'})

    async def test_requests_without_token_still_require_authentication(self):
        self.auth.reset_mock()
        response = await self.client.get('/skills/catalog/list-skills/scan/%3Cscan-marker%3E',
                                         headers={'token': ''})
        self.assertEqual(response.json()['code'], Code.CODE401.value)
        self.auth.assert_not_awaited()


def report_case_test(number, method, route, params):
    async def check(self):
        marker = f'report-{number:02d}-marker'
        path = route + '/scan-path/' + quote(f'<{marker}>', safe='')
        options = {'params': params}
        if method == 'POST':
            options['json'] = {}
        response = await self.client.request(method, path, **options)
        self.assert_private_error(response, 404)
        self.assertEqual(response.json()['code'], Code.CODE404.value)
        self.assertEqual(response.json()['message'], '请求的资源不存在')
        self.assertNotIn(marker, response.text)
        self.assertNotIn(route, response.text)
    return check


for number, method, route, params in REPORT_CASES:
    setattr(ErrorResponseSecurityTests, f'test_report_{number:02d}_LJ_leaks_{number - 1}',
            report_case_test(number, method, route, params))


if __name__ == '__main__':
    unittest.main()
