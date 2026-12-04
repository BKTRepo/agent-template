from fastapi import HTTPException
from tortoise.exceptions import DBConnectionError, OperationalError

from applications.user.models.user_model import CsAccountAllowlist
from configure import LOGGER


async def require_allowed_account(username: str) -> None:
    normalized = username.strip().upper()
    if not normalized.startswith('CS'):
        return

    try:
        entry = await CsAccountAllowlist.get_or_none(username=normalized)
    except (DBConnectionError, OperationalError) as exc:
        LOGGER.error('查询 CS 账号白名单失败: {}', exc)
        raise HTTPException(status_code=503, detail='账号白名单暂不可用，请联系管理员') from exc
    if entry is None or entry.username != normalized:
        raise HTTPException(status_code=403, detail='该 CS 账号未加入白名单，请联系管理员')
