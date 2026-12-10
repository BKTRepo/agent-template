# -*- coding: utf-8 -*-
import os
import shutil
import sys
import traceback
from typing import Dict, Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.staticfiles import StaticFiles
from tortoise import Tortoise
from tortoise.exceptions import DoesNotExist

from configure import PROJECT_CONFIG, LOGGER
from core.exceptions.http_exceptions import (
    request_validation_exception_handler,
    response_validation_exception_handler,
    http_exception_handler,
    null_point_exception_handler,
    app_exception_handler,
)
from core.middlewares.app_middleware import logging_middleware
from core.middlewares.auth_middleware import auth_middleware
from core.middlewares.request_context_middleware import request_context_middleware
from services import DependAuth


async def register_database(app: FastAPI) -> None:
    config: Dict[str, Any] = {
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
    # register_tortoise 会把初始化注册到 FastAPI 的生命周期回调；本项目在
    # lifespan 内调用此函数，后续初始化用户和开发者中心数据时连接尚未就绪。
    # 这里直接初始化，确保同一生命周期中可以立刻读写数据库。
    await Tortoise.init(config=config)

    # 云数据库的表结构由显式迁移脚本维护。开发者中心启动不自动扫描、创建其它业务表，
    # 避免在同事共用数据库中意外改动非本模块表结构。
    if not PROJECT_CONFIG.aerich_should_run_on_startup:
        return

    from aerich import Command

    # 确保迁移目录存在
    if not os.path.exists(PROJECT_CONFIG.MIGRATION_DIR):
        os.makedirs(PROJECT_CONFIG.MIGRATION_DIR)

    # 初始化Aerich命令
    command = Command(
        app='models',
        tortoise_config=config,
        location=PROJECT_CONFIG.MIGRATION_DIR,
    )

    # 初始化数据库和迁移
    try:
        # 当 safe 设置为 True 时，如果数据库中已经存在 Aerich 所需的迁移表（通常是 aerich 表），init_db 方法不会尝试去重新创建这些表，避免因为表已存在而抛出错误。
        # 当 safe 设置为 False 时，如果数据库中已经存在 Aerich 所需的迁移表，init_db 方法会尝试重新创建这些表，这可能会导致现有表被删除并重新创建，从而丢失表中的数据。
        await command.init_db(safe=True)
    except FileExistsError:
        pass

    await command.init()

    # 生成迁移文件
    try:
        await command.migrate(name="auto_migrate")
    except AttributeError as e:
        LOGGER.error(
            f"无法从数据库中检索模型历史记录, 请检查[migration]与[aerich]表记录是否一致: {e}\n错误回溯: {traceback.format_exc()}")
        if PROJECT_CONFIG.aerich_should_run_on_startup:
            shutil.rmtree(PROJECT_CONFIG.MIGRATION_DIR)
            await command.init_db(safe=True)
        else:
            raise RuntimeError(
                "数据库迁移元数据与本地[migration]不一致, 无法进行迁移, 请手工修复或从备份恢复后再启动应用")

    # 应用迁移
    await command.upgrade(run_in_transaction=True)


# 注册异常处理器
def register_exceptions(app: FastAPI) -> None:
    # 当 FastAPI 在解析和验证请求数据时发现问题，会触发 RequestValidationError 异常
    app.add_exception_handler(
        exc_class_or_status_code=RequestValidationError,
        handler=request_validation_exception_handler
    )
    # 当 FastAPI 在解析和验证响应数据时发现问题，会触发 ResponseValidationError 异常
    app.add_exception_handler(
        exc_class_or_status_code=ResponseValidationError,
        handler=response_validation_exception_handler
    )
    # 当发生 HTTP 相关的异常时，如 403 禁止访问、404 未找到等，会触发 HTTPException 异常
    app.add_exception_handler(
        exc_class_or_status_code=HTTPException,
        handler=http_exception_handler
    )
    # 当使用 Tortoise ORM 进行数据库查询时，如果查询结果为空，会触发 DoesNotExist 异常
    app.add_exception_handler(
        exc_class_or_status_code=DoesNotExist,
        handler=null_point_exception_handler
    )
    # 当发生未被其他特定异常处理器处理的异常时，会触发此函数
    app.add_exception_handler(IOError, app_exception_handler)
    app.add_exception_handler(OSError, app_exception_handler)
    app.add_exception_handler(KeyError, app_exception_handler)
    app.add_exception_handler(ValueError, app_exception_handler)
    app.add_exception_handler(IndexError, app_exception_handler)
    app.add_exception_handler(TypeError, app_exception_handler)
    app.add_exception_handler(MemoryError, app_exception_handler)
    app.add_exception_handler(ImportError, app_exception_handler)
    app.add_exception_handler(TimeoutError, app_exception_handler)
    app.add_exception_handler(RuntimeError, app_exception_handler)
    app.add_exception_handler(AttributeError, app_exception_handler)
    app.add_exception_handler(FileExistsError, app_exception_handler)
    app.add_exception_handler(FileNotFoundError, app_exception_handler)
    app.add_exception_handler(NotADirectoryError, app_exception_handler)
    app.add_exception_handler(DoesNotExist, app_exception_handler)
    app.add_exception_handler(
        exc_class_or_status_code=Exception,
        handler=app_exception_handler
    )


def register_middlewares(app: FastAPI):
    # 注册 CORS 中间件，CORS（跨域资源共享）中间件用于处理跨域请求，允许不同域名的客户端访问服务器资源
    app.add_middleware(
        CORSMiddleware,
        allow_origins=PROJECT_CONFIG.CORS_ORIGINS,
        allow_credentials=PROJECT_CONFIG.CORS_ALLOW_CREDENTIALS,
        allow_methods=PROJECT_CONFIG.CORS_ALLOW_METHODS,
        allow_headers=PROJECT_CONFIG.CORS_ALLOW_HEADERS,
        expose_headers=PROJECT_CONFIG.CORS_EXPOSE_METHODS,
        max_age=PROJECT_CONFIG.CORS_MAX_AGE,
    )
    # 注册 HTTP 请求中间件
    app.middleware('http')(auth_middleware)
    # 先做认证拦截，再做审计日志记录
    app.middleware('http')(logging_middleware)
    # 后做日志追溯链
    app.middleware('http')(request_context_middleware)


def register_routers(app: FastAPI) -> None:
    # 挂载静态文件
    app.mount("/static", StaticFiles(directory=PROJECT_CONFIG.STATIC_DIR), name="static")
    app.openapi_version = PROJECT_CONFIG.APP_OPENAPI_VERSION
    swagger_modules = sys.modules["fastapi.openapi.docs"].get_swagger_ui_html.__kwdefaults__
    swagger_modules["swagger_js_url"] = PROJECT_CONFIG.APP_OPENAPI_JS_URL
    swagger_modules["swagger_css_url"] = PROJECT_CONFIG.APP_OPENAPI_CSS_URL
    swagger_modules["swagger_favicon_url"] = PROJECT_CONFIG.APP_OPENAPI_FAVICON_URL
    redoc_modules = sys.modules["fastapi.openapi.docs"].get_redoc_html.__kwdefaults__
    redoc_modules["redoc_js_url"] = "/static/redoc/bundles/redoc.standalone.js"
    redoc_modules["redoc_favicon_url"] = "/static/redoc/favicon.png"

    # 导入路由蓝图
    from applications.base.views import base_public, base_secure, router_secure, audit_secure
    from applications.user.views import user_public_router, user_secure_router
    from applications.zhaoyunlong.views import realtime_test_case_router
    from applications.agent.views import mcp_servers_router, skills_router
    from applications.conversation.exceptions import ConversationBusinessError, conversation_business_error_handler
    from applications.conversation.views import chat_router as legacy_chat_router, history_router
    from applications.conversation.views.artifact_view import artifact_router
    from applications.conversation.views.asset_view import asset_router
    from applications.knowledge_base.views import knowledge_router
    from applications.model_config.views import model_router
    from applications.wrq.agent.views.overview_view import overview_router
    from applications.chat.views import chat_router
    from applications.chat.views.creator_view import creator_router, question_router

    # 挂在路由蓝图
    app.include_router(router=base_public, prefix="/base", tags=["基础服务"])
    app.include_router(router=base_secure, prefix="/base", tags=["基础服务"], dependencies=[DependAuth])
    app.include_router(router=audit_secure, prefix="/base", tags=["基础服务-审计模块"], dependencies=[DependAuth])
    app.include_router(router=router_secure, prefix="/base", tags=["基础服务-路由模块"], dependencies=[DependAuth])
    app.include_router(router=user_public_router, prefix="/user", tags=["用户服务"])
    app.include_router(router=user_secure_router, prefix="/user", tags=["用户服务"], dependencies=[DependAuth])
    # 开发者中心在线调试：同步运行 Docker 沙箱并生成 Excel 测试用例文档。
    app.include_router(router=realtime_test_case_router, prefix="/realtime-test-case-gen",tags=["开发者中心-在线调试"], )

    from applications.wrq.agent.views.knowledge_view import search_router
    app.include_router(search_router, prefix="/skills", tags=["知识库MCP"])
    app.include_router(router=skills_router, prefix="/skills", tags=["开发者中心-Agent技能"], dependencies=[DependAuth])
    app.include_router(overview_router, prefix="/overview", tags=["总览"], dependencies=[DependAuth])
    app.include_router(router=knowledge_router, prefix="/knowledge-bases", tags=["知识库与文件管理"], dependencies=[DependAuth])
    from applications.knowledge_base.views.conversion_view import conversion_router
    app.include_router(conversion_router, prefix="/api", tags=["知识库-文件处理"], dependencies=[DependAuth])

    app.include_router(router=legacy_chat_router, prefix="/chat", tags=["RAG-对话"], dependencies=[DependAuth])
    app.add_exception_handler(ConversationBusinessError, conversation_business_error_handler)
    app.include_router(artifact_router)
    app.include_router(asset_router)
    app.include_router(router=history_router, prefix="/conversations", tags=["RAG-历史"], dependencies=[DependAuth])
    app.include_router(router=model_router, prefix="/model-configs", tags=["RAG-模型配置"], dependencies=[DependAuth])
    app.include_router(chat_router, prefix="/chat", tags=["悬浮对话台"], dependencies=[DependAuth])
    app.include_router(creator_router, prefix="/skills/creator", tags=["Skill Creator"], dependencies=[DependAuth])
    app.include_router(question_router, prefix="/chat/question", tags=["悬浮对话澄清"], dependencies=[DependAuth])
    app.include_router(router=mcp_servers_router, prefix="/mcp-servers", tags=["RAG-MCP服务"], dependencies=[DependAuth])
