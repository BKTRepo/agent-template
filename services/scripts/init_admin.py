# -*- coding: utf-8 -*-
"""初始化管理员账号（直接运行脚本时使用）"""

import asyncio

from tortoise import Tortoise

import _bootstrap  # noqa: F401  将项目根目录加入 sys.path
from applications.user.models.user_model import User
from configure import PROJECT_CONFIG
import os
from services.login_security import require_strong_password
from services import get_password_hash


def build_tortoise_config():
    return {
        "connections": PROJECT_CONFIG.DATABASE_CONNECTIONS,
        "apps": {
            "models": {
                "models": PROJECT_CONFIG.APPLICATIONS_MODELS,
                "default_connection": "default"
            }
        },
        "use_tz": False,
        "timezone": "Asia/Shanghai",
    }


async def init_admin():
    await Tortoise.init(config=build_tortoise_config())

    password = os.environ.get("PLATFORM_ADMIN_PASSWORD", "")
    require_strong_password(password)
    existing = await User.get_or_none(username="admin")
    if existing:
        print("管理员账号已存在，更新密码...")
        existing.password = get_password_hash(password)
        existing.token_version += 1
        existing.is_active = True
        existing.is_superuser = True
        await existing.save()
    else:
        print("创建管理员账号...")
        await User.create(
            username="admin",
            alias="系统管理员",
            email="admin@test.com",
            phone="18888888888",
            avatar="/static/avatar/default/20250101010101.png",
            password=get_password_hash(password),
            is_active=True,
            is_superuser=True,
        )

    await Tortoise.close_connections()
    print("✅ 管理员账号就绪！")
    print("   用户名: admin")



if __name__ == "__main__":
    asyncio.run(init_admin())
