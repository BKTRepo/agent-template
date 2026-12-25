"""平台口令策略和跨进程登录尝试限制。"""
import hashlib
import re
import secrets
import unicodedata
from contextlib import asynccontextmanager

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError

from configure import PROJECT_CONFIG

PASSWORD_HINT = "密码须为 12 至 128 位，包含大小写字母、数字、符号中的至少三类"
LOGIN_DENIED = "账号或密码错误，或账号暂时无法登录"
# 在验证密码前原子预占一次机会，避免并发请求同时通过检查。
RESERVE = """
local n = tonumber(redis.call('GET', KEYS[1]) or '0')
if n >= 5 then return 0 end
n = redis.call('INCR', KEYS[1])
if n == 1 or n == 5 then redis.call('EXPIRE', KEYS[1], 900) end
return 1
"""


def strong_password(value: str) -> bool:
    if not 12 <= len(value) <= 128 or len(set(value)) < 5:
        return False
    # 部署工具生成的长随机十六进制密钥也是有效口令。
    if re.fullmatch(r"[a-fA-F0-9]{32,128}", value) and len(set(value.lower())) >= 10:
        return True
    return sum(bool(re.search(pattern, value)) for pattern in
               (r"[A-Z]", r"[a-z]", r"[0-9]", r"[^\w\s]|_")) >= 3


def require_strong_password(value: str) -> None:
    if not strong_password(value):
        raise HTTPException(400, PASSWORD_HINT)


def random_password() -> str:
    return "Aa9!" + secrets.token_urlsafe(32)


@asynccontextmanager
async def login_attempt(account: str):
    normalized = unicodedata.normalize("NFKC", account).strip().casefold()
    key = "auth:login-attempt:" + hashlib.sha256(normalized.encode()).hexdigest()
    async with Redis.from_url(PROJECT_CONFIG.REDIS_URL or PROJECT_CONFIG.build_redis_url(db=0),
                              socket_connect_timeout=3, socket_timeout=3) as client:
        try:
            if not await client.eval(RESERVE, 1, key):
                raise HTTPException(401, LOGIN_DENIED)
            yield
            await client.delete(key)
        except RedisError:
            raise HTTPException(503, "登录服务暂不可用，请稍后重试") from None
