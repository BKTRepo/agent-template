"""Additional password encryption for HTTPS login, using one-use Redis keys."""
import base64
import binascii
import json
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError

KEY_TTL_SECONDS = 120
KEY_PREFIX = "auth:password-key:"
INVALID_ENVELOPE = "登录加密信息无效或已过期，请重新登录"


def _redis():
    from configure import PROJECT_CONFIG
    return Redis.from_url(
        PROJECT_CONFIG.REDIS_URL or PROJECT_CONFIG.build_redis_url(db=0),
        socket_connect_timeout=3, socket_timeout=3,
    )


async def issue_password_key(username: str) -> dict:
    key_id = secrets.token_hex(16)
    key = base64.b64encode(AESGCM.generate_key(bit_length=256)).decode("ascii")
    record = json.dumps({"username": username, "key": key}, ensure_ascii=False)
    try:
        async with _redis() as client:
            stored = await client.set(KEY_PREFIX + key_id, record, ex=KEY_TTL_SECONDS, nx=True)
            if not stored:
                raise HTTPException(503, "登录服务暂不可用，请稍后重试")
    except RedisError:
        raise HTTPException(503, "登录服务暂不可用，请稍后重试") from None
    return {"key_id": key_id, "key": key, "algorithm": "AES-256-GCM", "expires_in": KEY_TTL_SECONDS}


async def decrypt_login_password(credentials) -> str:
    try:
        async with _redis() as client:
            # Atomic consumption prevents two workers accepting the same envelope.
            record = await client.getdel(KEY_PREFIX + credentials.key_id)
    except RedisError:
        raise HTTPException(503, "登录服务暂不可用，请稍后重试") from None
    try:
        if not record:
            raise ValueError("missing key")
        data = json.loads(record)
        if data["username"] != credentials.username:
            raise ValueError("account mismatch")
        key = base64.b64decode(data["key"], validate=True)
        iv = base64.b64decode(credentials.iv, validate=True)
        ciphertext = base64.b64decode(credentials.encrypted_password, validate=True)
        if len(key) != 32 or len(iv) != 12 or not 16 <= len(ciphertext) <= 1036:
            raise ValueError("invalid envelope size")
        aad = f"login-password:v1:{credentials.key_id}:{credentials.username}".encode("utf-8")
        password = AESGCM(key).decrypt(iv, ciphertext, aad).decode("utf-8")
        if len(password) > 255:
            raise ValueError("password too long")
        return password
    except (ValueError, KeyError, TypeError, binascii.Error, InvalidTag):
        raise HTTPException(400, INVALID_ENVELOPE) from None
