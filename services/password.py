# -*- coding: utf-8 -*-
from datetime import datetime, timezone
from uuid import uuid4
import jwt
from passlib import pwd
from passlib.context import CryptContext

from applications.base.schemas.token_schema import JWTPayload
from configure import PROJECT_CONFIG

pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def generate_password() -> str:
    return pwd.genword()


def create_access_token(*, data: JWTPayload, token_version: int = 0):
    payload = data.model_dump().copy()
    payload["token_version"] = token_version
    payload["iat"] = int(datetime.now(timezone.utc).timestamp())
    payload["jti"] = uuid4().hex
    encoded_jwt = jwt.encode(
        payload,
        PROJECT_CONFIG.AUTH_SECRET_KEY,
        algorithm=PROJECT_CONFIG.AUTH_JWT_ALGORITHM
    )
    return encoded_jwt


def session_minutes() -> int:
    return min(30, PROJECT_CONFIG.AUTH_JWT_ACCESS_TOKEN_EXPIRE_MINUTES)


def decode_session(token: str) -> dict:
    payload = jwt.decode(token, PROJECT_CONFIG.AUTH_SECRET_KEY, algorithms=[PROJECT_CONFIG.AUTH_JWT_ALGORITHM],
                         options={"require": ["exp", "iat", "user_id"]})
    issued, expires = payload["iat"], payload["exp"]
    if not isinstance(issued, int) or not isinstance(expires, int) or not (
        0 < expires - issued <= session_minutes() * 60
    ):
        raise jwt.InvalidTokenError("会话有效期不符合当前策略")
    return payload
