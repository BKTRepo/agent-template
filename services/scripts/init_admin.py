# -*- coding: utf-8 -*-
"""初始化管理员账号（直接运行脚本时使用）"""

import asyncio
import os

from tortoise import Tortoise

import _bootstrap  # noqa: F401  将项目根目录加入 sys.path
from applications.user.models.user_model import User
from configure import PROJECT_CONFIG
from services import get_password_hash
from services.bootstrap_credentials import admin_credentials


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
    username, password = admin_credentials()
    await Tortoise.init(config=build_tortoise_config())

    existing = await User.get_or_none(username=username)
    if existing:
        if os.environ.get('PLATFORM_ADMIN_RESET_PASSWORD') != 'true':
            await Tortoise.close_connections()
            print('管理员已存在，未修改；显式设置 PLATFORM_ADMIN_RESET_PASSWORD=true 才允许重置。')
            return
        print("管理员账号已存在，更新密码...")
        existing.password = get_password_hash(password)
        existing.is_active = True
        existing.is_superuser = True
        await existing.save()
    else:
        print("创建管理员账号...")
        await User.create(
            username=username,
            alias="系统管理员",
            email="",
            phone="",
            avatar="/static/avatar/default/20250101010101.png",
            password=get_password_hash(password),
            is_active=True,
            is_superuser=True,
        )

    await Tortoise.close_connections()
    print("✅ 管理员账号就绪！")
    print(f"   用户名: {username}")
    print("   密码已使用部署配置设置，不输出明文。")


if __name__ == "__main__":
    asyncio.run(init_admin())
