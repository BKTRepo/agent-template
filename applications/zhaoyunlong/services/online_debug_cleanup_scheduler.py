"""在线调试过期结果的定时清理任务。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from applications.zhaoyunlong.models.online_debug_run_model import OnlineDebugRun

from .online_debug_service import OnlineDebugService


async def cleanup_expired_online_debug_data() -> None:
    """只清理到期的结果目录和诊断文件，保留调试任务和版本关联。"""
    service = OnlineDebugService()
    retention = timedelta(seconds=service.retention_seconds)
    # 按磁盘上的任务编号分批查索引，不扫描历年保留的调试记录。
    candidates = await asyncio.to_thread(service.stored_run_ids)
    protected = set()
    for start in range(0, len(candidates), 500):
        rows = await OnlineDebugRun.filter(run_id__in=candidates[start:start + 500]).order_by().values(
            'run_id', 'status', 'expires_at', 'finished_at', 'started_at',
        )
        expired = []
        for row in rows:
            if row['status'] not in ('completed', 'failed'):
                protected.add(row['run_id'])
                continue
            expiry = row['expires_at']
            # 旧失败任务可能缺少结束时间和有效期。缺少全部时间时沿用文件清理规则。
            anchor = row['finished_at'] or row['started_at']
            if expiry is None and row['status'] == 'failed' and anchor:
                expiry = anchor + retention
            if expiry is None:
                continue
            if expiry <= datetime.now(expiry.tzinfo):
                expired.append(row['run_id'])
            else:
                protected.add(row['run_id'])
        if expired:
            await asyncio.to_thread(service.remove_run_directories, expired)
    # 没有关联任务或过期时间的文件仍按元数据和文件时间清理。
    await asyncio.to_thread(service.cleanup_expired_runs, protected)
    # 兜底清理可能已提前删掉文件，技能状态同步不能依赖目录是否存在。
    from applications.wrq.agent.services.developer_skill_crud import DeveloperSkillCrud
    await DeveloperSkillCrud().preserve_debug_outcomes()


def create_online_debug_cleanup_scheduler() -> AsyncIOScheduler:
    """创建每天北京时间凌晨三点执行一次的在线调试清理调度器。"""
    scheduler = AsyncIOScheduler(timezone=ZoneInfo("Asia/Shanghai"))
    scheduler.add_job(
        cleanup_expired_online_debug_data,
        trigger="cron",
        hour=3,
        minute=0,
        id="online-debug-expired-data-cleanup",
        replace_existing=True,
        coalesce=True,
        misfire_grace_time=60 * 60,
    )
    return scheduler
