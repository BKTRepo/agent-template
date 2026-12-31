"""python -m applications.wrq.main；不初始化用户，不自动迁移任何表。"""
import asyncio
import sys
from contextlib import asynccontextmanager, suppress
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
from fastapi import FastAPI
from tortoise import Tortoise
from applications.wrq.agent.views import skills_router
from applications.wrq.agent.views.overview_view import overview_router
from applications.wrq.auth import DependAuth
from applications.wrq.database import wrq_connections
from configure import PROJECT_CONFIG

@asynccontextmanager
async def lifespan(app):
    # 本模块显式只初始化连接；启动不执行迁移或初始化用户。
    await Tortoise.init(config={
        'connections': wrq_connections(PROJECT_CONFIG.DATABASE_CONNECTIONS),
        'apps': {'models': {'models': PROJECT_CONFIG.APPLICATIONS_MODELS, 'default_connection': 'default'}},
        'use_tz': False, 'timezone': 'Asia/Shanghai'})
    from applications.wrq.agent.services.skill_import_cleanup import cleanup_loop
    from services.sandbox_handoff import watch_sandboxes, stop_followers
    sandbox_watcher = asyncio.create_task(watch_sandboxes(chat=False), name="debug-handoff")
    cleanup_task = asyncio.create_task(cleanup_loop(), name='skill-import-cleanup')
    try:
        yield
    finally:
        cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup_task
        await stop_followers(sandbox_watcher, chat=False)
        await Tortoise.close_connections()

app=FastAPI(title='WRQ 开发者中心',lifespan=lifespan)
app.include_router(skills_router,prefix='/skills')
app.include_router(overview_router, prefix='/overview', tags=['总览'], dependencies=[DependAuth])
from applications.wrq.agent.views.knowledge_view import search_router
app.include_router(search_router,prefix='/skills')

@app.get('/health')
async def health():
    from tortoise import connections
    await connections.get('default').execute_query('SELECT 1')
    return {'status':'ok','module':'wrq'}

if __name__=='__main__':
    import uvicorn
    uvicorn.run(app,host=PROJECT_CONFIG.SERVER_HOST,port=PROJECT_CONFIG.SERVER_PORT)
