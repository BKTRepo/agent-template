# -*- coding: utf-8 -*-
import asyncio
import sys
from contextlib import suppress
from contextlib import asynccontextmanager

# 云 MySQL 要求 TLS。asyncmy 在 Windows 的 ProactorEventLoop 下执行 TLS
# 升级会触发 WinError 87，因此本地启动统一使用 SelectorEventLoop。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from fastapi import FastAPI
from fastapi.routing import APIRoute
from tortoise import Tortoise
from tortoise.exceptions import DBConnectionError

from core.initializations import (
    register_database,
    register_exceptions,
    register_middlewares,
    register_routers,
    init_database_table,
)
from core.responses import SuccessResponse
from services.sandbox_handoff import watch_sandboxes, stop_followers
from applications.conversation.services.asset_cleanup import register_asset_cleanup
from applications.zhaoyunlong.services.online_debug_cleanup_scheduler import (
    create_online_debug_cleanup_scheduler,
)

try:
    from configure import PROJECT_CONFIG, ROUTER_SUMMARY, ROUTER_TAGS
except ImportError:
    from core.exceptions import NotImplementedException

    raise NotImplementedException(message="导入依赖配置失败,请检查 configure.project_config.py 文件")


@asynccontextmanager
async def lifespan(app: FastAPI):
    online_debug_scheduler = None
    chat_cleanup_task = None
    sandbox_watcher = None
    skill_import_cleanup_task = None
    try:
        try:
            await register_database(app)
        except DBConnectionError as exc:
            raise RuntimeError(f"数据库连接失败，请检查连接配置: {exc}") from exc
        await init_database_table(app)

        from applications.chat.services.cleanup import cleanup_loop
        sandbox_watcher = asyncio.create_task(watch_sandboxes(), name="sandbox-handoff")
        chat_cleanup_task = asyncio.create_task(cleanup_loop(), name="chat-cleanup")
        from applications.wrq.agent.services.skill_import_cleanup import cleanup_loop as import_cleanup_loop
        skill_import_cleanup_task = asyncio.create_task(import_cleanup_loop(), name="skill-import-cleanup")

        for route in app.routes:
            if isinstance(route, APIRoute):
                ROUTER_SUMMARY[route.path] = route.summary
                ROUTER_TAGS[route.path] = route.tags
        online_debug_scheduler = create_online_debug_cleanup_scheduler()
        register_asset_cleanup(online_debug_scheduler)
        online_debug_scheduler.start()
        yield
    finally:
        if skill_import_cleanup_task is not None:
            skill_import_cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await skill_import_cleanup_task
        from applications.chat.services.model_health import close_health_cache
        from applications.chat.services.history_files import close_history_workers
        if chat_cleanup_task is not None:
            chat_cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await chat_cleanup_task
        if sandbox_watcher is not None:
            await stop_followers(sandbox_watcher)
        await close_health_cache()
        if online_debug_scheduler is not None:
            online_debug_scheduler.shutdown(wait=False)
        await close_history_workers()
        await Tortoise.close_connections()


app = FastAPI(
    title=PROJECT_CONFIG.APP_TITLE,
    description=PROJECT_CONFIG.APP_DESCRIPTION,
    version=PROJECT_CONFIG.APP_VERSION,
    docs_url=PROJECT_CONFIG.APP_DOCS_URL,
    redoc_url=PROJECT_CONFIG.APP_REDOC_URL,
    openapi_url=PROJECT_CONFIG.APP_OPENAPI_URL,
    debug=PROJECT_CONFIG.SERVER_DEBUG,
    lifespan=lifespan,
)

register_exceptions(app)
register_middlewares(app)
register_routers(app)


@app.get("/", summary="root", tags=["基础服务"])
async def root():
    return SuccessResponse(message="FastAPI Applications Started Successfully!")


@app.get("/health", summary="健康检查", tags=["基础服务"])
async def health_check():
    return {"status": "ok", "version": PROJECT_CONFIG.APP_VERSION, "orm": "tortoise-orm"}


if __name__ == '__main__':
    import uvicorn

    uvicorn.run(
        app=PROJECT_CONFIG.SERVER_APP,
        host=PROJECT_CONFIG.SERVER_HOST,
        port=PROJECT_CONFIG.SERVER_PORT,
        reload=PROJECT_CONFIG.SERVER_DEBUG,
        reload_delay=PROJECT_CONFIG.SERVER_DELAY,
        reload_excludes=PROJECT_CONFIG.SERVER_RELOAD_EXCLUDES,
        log_config=None,
        log_level=None,
    )

    # ========== 启动命令（在项目根目录下执行，且保证 PYTHONPATH 含所在目录）==========
    # Worker（消费 default + autotest_queue）：
    #   Windows（单线程）：celery -A celery_scheduler.celery_worker worker -Q default,autotest_queue --pool=solo -l INFO
    #   Linux：          celery -A celery_scheduler.celery_worker worker -Q default,autotest_queue -c 4 -l INFO
    # Beat（知识库任务恢复巡检，必须单独起一个进程）：
    #   celery -A celery_scheduler.celery_worker beat -l INFO
