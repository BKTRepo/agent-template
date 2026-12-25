import base64
import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("login_encryption_under_test", ROOT / "services/login_encryption.py")
encryption = importlib.util.module_from_spec(spec)
spec.loader.exec_module(encryption)


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.expiry = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def set(self, key, value, ex, nx):
        if nx and key in self.values:
            return False
        self.values[key] = value
        self.expiry[key] = ex
        return True

    async def getdel(self, key):
        return self.values.pop(key, None)


class LoginEncryptionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.redis = MemoryRedis()
        self.patcher = patch.object(encryption, "_redis", return_value=self.redis)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    async def envelope(self, username="308648", password="TestPassword123!"):
        challenge = await encryption.issue_password_key(username)
        iv = b"\x01" * 12
        aad = f"login-password:v1:{challenge['key_id']}:{username}".encode()
        ciphertext = AESGCM(base64.b64decode(challenge["key"])).encrypt(iv, password.encode(), aad)
        return SimpleNamespace(username=username, key_id=challenge["key_id"],
            iv=base64.b64encode(iv).decode(), encrypted_password=base64.b64encode(ciphertext).decode())

    async def test_roundtrip_and_one_use(self):
        envelope = await self.envelope()
        self.assertEqual(await encryption.decrypt_login_password(envelope), "TestPassword123!")
        with self.assertRaises(HTTPException) as error:
            await encryption.decrypt_login_password(envelope)
        self.assertEqual(error.exception.status_code, 400)

    async def test_expiration_and_account_binding(self):
        envelope = await self.envelope()
        self.assertEqual(self.redis.expiry[encryption.KEY_PREFIX + envelope.key_id], 120)
        self.redis.values.clear()  # Simulate Redis TTL expiration.
        with self.assertRaises(HTTPException):
            await encryption.decrypt_login_password(envelope)
        envelope = await self.envelope()
        envelope.username = "other-account"
        with self.assertRaises(HTTPException):
            await encryption.decrypt_login_password(envelope)

    async def test_invalid_envelope_is_rejected(self):
        for field, value in (("iv", "invalid!"), ("encrypted_password", "invalid!")):
            envelope = await self.envelope()
            setattr(envelope, field, value)
            with self.assertRaises(HTTPException) as error:
                await encryption.decrypt_login_password(envelope)
            self.assertEqual(error.exception.detail, encryption.INVALID_ENVELOPE)

    async def test_redis_failure_is_retryable(self):
        with patch.object(encryption, "_redis", side_effect=RedisConnectionError("offline")):
            with self.assertRaises(HTTPException) as error:
                await encryption.issue_password_key("308648")
            self.assertEqual(error.exception.status_code, 503)

    async def test_browser_webcrypto_to_python(self):
        source = ROOT.parent / "agent-template-dev-zyl-frontend/src/lib/loginEncryption.ts"
        if not source.exists():
            self.skipTest("Frontend worktree required for cross-language verification")
        for username, password in (("308648", "TestPassword123!"), ("测试用户", "口令Aa123!😃")):
            challenge = await encryption.issue_password_key(username)
            script = """
import { readFileSync } from 'node:fs';
const { encryptLoginPassword } = await import(process.argv[1]);
const data = JSON.parse(readFileSync(0, 'utf8'));
console.log(JSON.stringify(await encryptLoginPassword(data.username, data.password, data.challenge)));
"""
            result = subprocess.run(["node", "--input-type=module", "-e", script, source.as_uri()],
                input=json.dumps({"username": username, "password": password, "challenge": challenge}),
                text=True, encoding="utf-8", capture_output=True, check=True)
            envelope = json.loads(result.stdout)
            self.assertNotIn("password", envelope)
            self.assertEqual(await encryption.decrypt_login_password(SimpleNamespace(**envelope)), password)


if __name__ == "__main__":
    unittest.main()
