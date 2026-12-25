# -*- coding: utf-8 -*-
from datetime import datetime
from typing import Optional, List

from tortoise.exceptions import DoesNotExist
from tortoise.expressions import F

from applications.base.schemas.token_schema import CredentialsSchema
from applications.base.services.scaffold import ScaffoldCrud
from applications.user.models.user_model import User
from applications.user.schemas.user_schema import UserCreate, UserUpdate, UserBatchDelete
from applications.user.services.cs_account_allowlist import require_allowed_account
from configure import LOGGER
from core.exceptions import (
    NotFoundException,
    DataAlreadyExistsException,
    ParameterException,
)
from fastapi import HTTPException
from services.login_security import LOGIN_DENIED, login_attempt, require_strong_password, strong_password, random_password
from services import verify_password, get_password_hash


_DUMMY_HASH = get_password_hash(random_password())


class UserCrud(ScaffoldCrud[User, UserCreate, UserUpdate]):
    def __init__(self):
        super().__init__(model=User)

    async def get_by_id(self, user_id: int, on_error: bool = True, **kwargs) -> Optional[User]:
        if not user_id:
            error_message: str = "查询用户信息失败, 参数(user_id)不允许为空"
            LOGGER.error(error_message)
            raise ParameterException(message=error_message)
        instance = await self.get_or_none(id=user_id, **kwargs)
        if not instance and on_error:
            error_message: str = f"查询用户信息失败, 用户(id={user_id})不存在"
            LOGGER.error(error_message)
            raise NotFoundException(message=error_message)
        return instance

    async def get_by_username(self, username: str, on_error: bool = True, **kwargs) -> Optional[User]:
        if not username:
            error_message: str = "查询用户信息失败, 参数(username)不允许为空"
            LOGGER.error(error_message)
            raise ParameterException(message=error_message)
        instance = await self.model.filter(username=username, **kwargs).first()
        if not instance and on_error:
            error_message: str = f"查询用户信息失败, 用户(username={username})不存在"
            LOGGER.error(error_message)
            raise NotFoundException(message=error_message)
        return instance

    async def get_by_alias(self, alias: str, on_error: bool = True, **kwargs) -> Optional[List[User]]:
        if not alias:
            error_message: str = "查询用户信息失败, 参数(alias)不允许为空"
            LOGGER.error(error_message)
            raise ParameterException(message=error_message)
        instance = await self.model.filter(alias=alias, **kwargs).all()
        if not instance and on_error:
            error_message: str = f"查询用户信息失败, 用户(alias={alias})不存在"
            LOGGER.error(error_message)
            raise NotFoundException(message=error_message)
        return instance

    async def authenticate(self, credentials: CredentialsSchema) -> User:
        user = await self.model.filter(username=credentials.username).first()
        async with login_attempt(user.username if user else credentials.username):
            verified = verify_password(credentials.password, user.password if user else _DUMMY_HASH)
            if not (user and verified and strong_password(credentials.password)
                    and user.state == 0 and user.is_active):
                raise HTTPException(401, LOGIN_DENIED)
            await require_allowed_account(user.username)
        return user

    async def update_last_login(self, id: int) -> None:
        user = await self.model.get(id=id)
        user.last_login = datetime.now()
        await user.save()

    async def create_user(self, user_in: UserCreate) -> User:
        if user_in.is_superuser:
            raise HTTPException(403, "注册账号不能授予管理员权限")
        username = user_in.username
        await require_allowed_account(username)
        instances = await self.model.filter(username=username, state__not=1).first()
        if instances:
            raise DataAlreadyExistsException(message=f"用户(username={username})信息已存在")

        require_strong_password(user_in.password)
        user_in.password = get_password_hash(password=user_in.password)
        instance = await self.create(user_in)
        return instance

    async def delete_user(self, user_id: int, **kwargs) -> User:
        instance = await self.model.filter(id=user_id, **kwargs).first()
        if not instance:
            raise NotFoundException(message=f"用户(id={user_id})信息不存在")

        instance.state = 1
        instance.is_active = 0
        instance.token_version += 1  # 吊销用户所有Token
        await instance.save()
        return instance

    async def delete_users(self, user_in: UserBatchDelete) -> Optional[List[int]]:
        user_ids: Optional[List[int]] = user_in.user_ids
        if user_ids:
            deleted_ids = await self.model.filter(id__in=user_ids).exclude(state=1).values_list("id", flat=True)
            if deleted_ids:
                await self.model.filter(id__in=deleted_ids).update(state=1, token_version=F('token_version') + 1)
        else:
            deleted_ids = None
        return deleted_ids

    async def update_user(self, user_in: UserUpdate) -> User:
        user_id: int = user_in.id
        user_if: dict = {
            key: value for key, value in user_in.items()
            if value is not None
        }
        try:
            instance = await self.update(id=user_id, obj_in=user_if)
        except DoesNotExist as e:
            raise NotFoundException(message=f"用户(id={user_id})信息不存在")

        return instance

    async def reset_password(self, user_id: int, new_password: str):
        instance = await self.get_by_id(user_id=user_id, on_error=True)
        if instance.is_superuser:
            raise HTTPException(403, "不允许重置超级用户密码")

        require_strong_password(new_password)
        instance.password = get_password_hash(password=new_password)
        instance.token_version += 1  # 吊销用户所有Token
        await instance.save()
        data = await instance.to_dict(exclude_fields=["id", "password"])
        return data

    async def update_password(self, user_id: int, new_password: str) -> User:
        """
        用户修改密码：更新密码并吊销所有Token

        :param user_id: 用户ID
        :param new_password: 新密码（明文）
        :return: 更新后的用户实例
        """
        instance = await self.get_by_id(user_id=user_id, on_error=True)
        require_strong_password(new_password)
        instance.password = get_password_hash(password=new_password)
        instance.token_version += 1  # 吊销用户所有Token
        await instance.save()
        return instance

    async def logout(self, user_id: int) -> User:
        """
        用户主动登出：吊销所有Token

        :param user_id: 用户ID
        :return: 更新后的用户实例
        """
        instance = await self.get_by_id(user_id=user_id, on_error=True)
        instance.token_version += 1  # 吊销用户所有Token
        await instance.save()
        return instance
