from datetime import datetime
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from tortoise import Tortoise
from tortoise.exceptions import OperationalError

from applications.base.views.auth_view import auth_public, auth_secure
from applications.user.models.user_model import CsAccountAllowlist, User
from applications.user.services.technical_test_directory import DirectoryUser
from applications.user.views.user_view import user_public
from applications.wrq.auth import DependAuth as StandaloneAuth
from core.exceptions.http_exceptions import http_exception_handler
from core.middlewares.auth_middleware import auth_middleware
from enums import Code
from services import get_password_hash


class CsAccountAllowlistTests(unittest.IsolatedAsyncioTestCase):
    password = 'test-password-123'

    async def asyncSetUp(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={
            'models': ['applications.user.models.user_model'],
        })
        self.addAsyncCleanup(Tortoise.close_connections)
        await Tortoise.generate_schemas()
        app = FastAPI()
        app.add_exception_handler(HTTPException, http_exception_handler)
        app.add_middleware(BaseHTTPMiddleware, dispatch=auth_middleware)
        app.include_router(user_public, prefix='/user')
        app.include_router(auth_public, prefix='/base/auth')
        app.include_router(auth_secure, prefix='/base/auth')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='https://test')
        self.addAsyncCleanup(self.client.aclose)
        statistics = patch(
            'applications.wrq.agent.services.login_statistics.record_successful_login',
            new=AsyncMock(return_value=datetime(2026, 12, 4)),
        )
        self.record_login = statistics.start()
        self.addCleanup(statistics.stop)

    def assert_blocked(self, response):
        body = response.json()
        self.assertEqual(body['code'], Code.CODE403.value)
        self.assertEqual(body['message'], '该 CS 账号未加入白名单，请联系管理员')
        self.assertFalse(body.get('data'))

    def registration(self, username):
        return {'username': username, 'password': self.password, 'alias': username.strip(),
                'email': f'{username.strip()}@example.com'}

    async def login(self, username):
        return await self.client.post('/base/auth/access_token', json={
            'username': username, 'password': self.password,
        })

    async def test_http_credentials_reach_authentication(self):
        result = await self.client.post('http://test/base/auth/access_token', json={
            'username': 'employee', 'password': self.password})
        self.assertEqual(result.json()["status"], "failure")

    async def test_existing_weak_password_can_login_and_wrong_password_fails(self):
        missing = await self.login('employee')
        await User.create(**{**self.registration('employee'), 'password': get_password_hash('123456')})
        wrong = await self.login('employee')
        weak = await self.client.post('/base/auth/access_token', json={'username': 'employee', 'password': '123456'})
        self.assertEqual(weak.json()['status'], 'success')
        self.assertEqual(missing.json()['status'], 'failure')
        for result in (wrong,):
            self.assertEqual((result.status_code, result.json()), (missing.status_code, missing.json()))
        self.record_login.assert_awaited_once()

    async def test_repeated_wrong_password_does_not_lock_account(self):
        await User.create(**{**self.registration('employee'), 'password': get_password_hash('123456')})
        for _ in range(6):
            response = await self.login('employee')
            self.assertEqual(response.json()['status'], 'failure')
        response = await self.client.post('/base/auth/access_token', json={'username': 'employee', 'password': '123456'})
        self.assertEqual(response.json()['status'], 'success')

    async def test_weak_registration_is_rejected(self):
        result = await self.client.post('/user/create', json={**self.registration('employee'), 'password': '123456'})
        self.assertEqual(result.json()['status'], 'failure')
        self.assertFalse(await User.all().exists())

    async def test_successful_logout_revokes_only_the_presented_short_session(self):
        from services.password import decode_session
        await User.create(**{**self.registration('employee'), 'password': get_password_hash(self.password)})
        first = (await self.login('employee')).json()['data']['access_token']
        other = (await self.login('employee')).json()['data']['access_token']
        claims = decode_session(first)
        self.assertLessEqual(claims['exp'] - claims['iat'], 1800)
        self.assertNotEqual(first, other)
        revoked = set()

        async def lookup(token):
            return token in revoked

        async def save(token, expires):
            revoked.add(token)

        with patch('services.token_revocation.revoke', save), patch('services.token_revocation.is_revoked', lookup):
            logout = await self.client.post('/base/auth/logout', headers={'token': first})
            self.assertEqual(logout.json()['status'], 'success')
            for token, status in ((first, 'failure'), (other, 'success')):
                result = await self.client.post('/base/auth/userinfo', headers={'token': token})
                self.assertEqual(result.json()['status'], status)

    async def test_registration_checks_cs_prefix_case_insensitively(self):
        response = await self.client.post('/user/create', json=self.registration(' cs1001 '))
        self.assert_blocked(response)
        self.assertFalse(await User.all().exists())

        await CsAccountAllowlist.create(username='CS1001')
        response = await self.client.post('/user/create', json=self.registration('cs1001'))
        self.assertEqual(response.json()['status'], 'success')
        self.assertTrue(await User.filter(username='cs1001').exists())

    async def test_existing_cs_account_requires_allowlist_to_sign_in(self):
        await User.create(**{**self.registration('Cs1002'), 'password': get_password_hash(self.password)})
        self.assert_blocked(await self.login('Cs1002'))
        self.record_login.assert_not_awaited()

        await CsAccountAllowlist.create(username='CS1002')
        response = await self.login('Cs1002')
        self.assertEqual(response.json()['status'], 'success')
        self.assertTrue(response.json()['data']['access_token'])
        self.record_login.assert_awaited_once()

    async def test_technical_test_login_only_creates_allowed_cs_account(self):
        with patch('applications.user.services.technical_test_directory.find_active_user',
                   new=AsyncMock(return_value=DirectoryUser(login_name='Cs1003', name='Tester', email='tester@example.com'))) as find:
            denied = await self.client.post('/base/auth/technical-test-login', json={'loginName': 'Cs1003'})
            self.assert_blocked(denied)
            self.assertFalse(await User.all().exists())
            find.assert_not_awaited()

            await CsAccountAllowlist.create(username='CS1003')
            allowed = await self.client.post('/base/auth/technical-test-login', json={'loginName': ' Cs1003 '})
        self.assertEqual(allowed.json()['status'], 'success')
        self.assertTrue(await User.filter(username='Cs1003').exists())
        find.assert_awaited_once_with('Cs1003')

    async def test_removing_whitelist_entry_blocks_existing_session(self):
        await CsAccountAllowlist.create(username='CS1004')
        await User.create(**{**self.registration('CS1004'), 'password': get_password_hash(self.password)})
        response = await self.login('CS1004')
        headers = {'token': response.json()['data']['access_token']}
        standalone = FastAPI()
        standalone.add_exception_handler(HTTPException, http_exception_handler)

        @standalone.get('/private', dependencies=[StandaloneAuth])
        async def private():
            return {'status': 'success'}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(standalone), base_url='https://test') as wrq:
            with patch('services.token_revocation.is_revoked', new=AsyncMock(return_value=False)):
                self.assertEqual((await self.client.post('/base/auth/userinfo', headers=headers)).json()['status'],
                                 'success')
                self.assertEqual((await wrq.get('/private', headers=headers)).json()['status'], 'success')
                await CsAccountAllowlist.filter(username='CS1004').delete()
                self.assert_blocked(await self.client.post('/base/auth/userinfo', headers=headers))
                self.assert_blocked(await wrq.get('/private', headers=headers))

    async def test_database_unavailable_blocks_cs_and_leaves_other_accounts_usable(self):
        with patch.object(CsAccountAllowlist, 'get_or_none', new=AsyncMock(side_effect=OperationalError)):
            denied = await self.client.post('/user/create', json=self.registration('CS1005'))
            self.assertIn('账号白名单暂不可用', denied.json()['message'])
            self.assertFalse(await User.filter(username='CS1005').exists())

            allowed = await self.client.post('/user/create', json=self.registration('employee1005'))
            self.assertEqual(allowed.json()['status'], 'success')
            self.assertTrue((await self.login('employee1005')).json()['data']['access_token'])
