"""开发者中心在线调试任务的创建、后台执行和查询服务。"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from applications.zhaoyunlong.models.online_debug_run_model import OnlineDebugRun as OnlineDebugRunModel
from configure import LOGGER
from services.sandbox_agents import safe_error_text

from .online_debug_service import (
    DEFAULT_RESULT_RETENTION_SECONDS, MAX_DEBUG_ERROR_CHARS, OnlineDebugError, OnlineDebugService,
)


class OnlineDebugRunNotFoundError(OnlineDebugError):
    """请求的在线调试任务不存在。"""


class OnlineDebugRunService:
    """使用进程内后台任务执行沙箱，并将运行状态写入数据库。"""

    _tasks: set[asyncio.Task[None]] = set()

    @classmethod
    async def create_and_start(
        cls,
        payload: dict[str, Any],
        owner_id: int,
        debugger: str,
    ) -> dict[str, Any]:
        """创建 queued 任务并立即调度后台沙箱执行。"""
        run_id = uuid.uuid4().hex
        from applications.wrq.knowledge import prepare_execution
        identity = payload.pop('_identity', None)
        if identity is None:
            raise OnlineDebugError('缺少可信调试身份')
        token = await prepare_execution(payload, identity, run_id)
        if token:
            payload['_knowledge_token'] = token
        record = await OnlineDebugRunModel.create(
            skill_id=int(payload["skill_id"]),
            run_id=run_id,
            status="queued",
            debugger=debugger[:64], owner_id=owner_id,
        )
        task = asyncio.create_task(
            cls._execute(record.id, run_id, payload, owner_id),
            name=f"online-debug-{run_id}",
        )
        cls._tasks.add(task)
        task.add_done_callback(cls._tasks.discard)
        return await cls.as_response(record)

    @staticmethod
    async def _run_sandbox(sandbox, record_id, run_id, payload, owner_id, model_id, order):
        """容器线程只上报事件，按到达顺序在主事件循环落库，收完再写任务终态。"""
        loop = asyncio.get_running_loop()
        updates = asyncio.Queue()

        def report(fields):
            loop.call_soon_threadsafe(updates.put_nowait, fields)

        async def persist():
            while (fields := await updates.get()) is not None:
                try:
                    await OnlineDebugRunModel.filter(id=record_id, status='running').update(**fields)
                except Exception as exc:
                    LOGGER.warning('调试模型链路记录失败: run_id={}, type={}', run_id, type(exc).__name__)

        await OnlineDebugRunModel.filter(id=record_id).update(model=model_id)
        writer = asyncio.create_task(persist())
        try:
            return await asyncio.to_thread(sandbox.run, payload, owner_id, run_id,
                                           model_id=model_id, direct_order=order, on_model_update=report)
        finally:
            updates.put_nowait(None)
            await writer

    @classmethod
    async def _execute(
        cls,
        record_id: int,
        run_id: str,
        payload: dict[str, Any],
        owner_id: int,
    ) -> None:
        """在线程中执行阻塞的 Docker 调用，再回到事件循环更新任务状态。"""
        started_at = datetime.now()
        await OnlineDebugRunModel.filter(id=record_id).update(
            status="running",
            started_at=started_at,
            error_message=None,
        )
        phase = 'prepare_debug'
        model_id = None
        retention_seconds = DEFAULT_RESULT_RETENTION_SECONDS
        try:
            sandbox = OnlineDebugService()
            retention_seconds = sandbox.retention_seconds
            phase = 'select_model'
            from applications.chat.services.model_health import direct_order, health, model_load, select_model
            samples = await health()
            reservation = f'debug:{run_id}'
            model_id = await select_model(samples=samples, reservation=reservation)
            if model_id is None:
                states = [f'{item["model"]}={item["status"]}' +
                          (f' (HTTP {item["http_status"]})' if item.get('http_status') else '')
                          for item in samples[:8]]
                detail = '、'.join(states) or '没有发现模型'
                raise OnlineDebugError(f'当前没有可用的健康模型；健康检查记录={detail}')
            phase = 'run_sandbox'
            async with model_load.track(model_id, reservation):
                result = await cls._run_sandbox(sandbox, record_id, run_id, payload, owner_id, model_id,
                                                direct_order(samples))
            phase = 'verify_knowledge'
            from applications.wrq.knowledge import verify_evidence
            await verify_evidence(run_id, payload.get('_knowledge_receipts', []), required=bool(payload.get('_knowledge_token')))
            phase = 'save_result'
            finished_at = datetime.now()
            expires_at = finished_at + timedelta(seconds=retention_seconds)
            await OnlineDebugRunModel.filter(id=record_id).update(
                status="completed",
                # 任务表只记录本次 run_id 目录；目录内的完整文件清单由 metadata.json 管理。
                result_file_path=str(result.result_dir),
                finished_at=finished_at,
                expires_at=expires_at,
                error_message=None,
            )
        except Exception as exc:
            finished_at = datetime.now()
            # 失败任务没有结果文件，也要在保留期后删除其错误记录。
            expires_at = finished_at + timedelta(seconds=retention_seconds)
            context = f'运行ID={run_id}；阶段={phase}'
            if model_id:
                context += f'；选用模型={model_id}'
            detail = str(exc) if isinstance(exc, OnlineDebugError) else f'{type(exc).__name__}：{exc}'
            error = safe_error_text(f'{context}；{detail}', limit=MAX_DEBUG_ERROR_CHARS,
                                    secrets=(payload.get('_knowledge_token'),))
            await OnlineDebugRunModel.filter(id=record_id).update(
                status="failed",
                finished_at=finished_at,
                expires_at=expires_at,
                error_message=error,
            )

        finally:
            from applications.wrq.models.knowledge_execution_model import KnowledgeExecution
            await KnowledgeExecution.filter(run_id=run_id).update(active=False)

    @classmethod
    async def get_run(
        cls,
        run_id: str,
    ) -> OnlineDebugRunModel:
        """按任务编号读取任务。"""
        record = await OnlineDebugRunModel.filter(run_id=run_id).first()
        if record is None:
            raise OnlineDebugRunNotFoundError("在线调试任务不存在")
        return record

    @classmethod
    async def get_latest_run(
        cls,
        skill_id: int,
    ) -> OnlineDebugRunModel:
        """读取某个技能最近创建的一次调试任务。"""
        query = OnlineDebugRunModel.filter(skill_id=skill_id)
        record = await query.order_by("-id").first()
        if record is None:
            raise OnlineDebugRunNotFoundError("该技能暂无在线调试任务")
        return record

    @classmethod
    async def authorize_record(cls, record, owner_id, is_superuser):
        if is_superuser or record.owner_id == owner_id:
            return record
        if record.owner_id is None:
            # Legacy ownership comes from trusted run metadata or an exact task association, never a display alias.
            from applications.wrq.agent.models.agent_model import SkillDebugRun
            from applications.user.models.user_model import User
            owner = await User.get_or_none(id=owner_id)
            if owner and await SkillDebugRun.filter(run_id=record.run_id, create_user_login_name=owner.username).exists():
                return record
            try:
                service = OnlineDebugService()
                metadata = await asyncio.to_thread(service._read_metadata, service.runs_dir / record.run_id)
                if metadata.get('owner_id') == owner_id:
                    return record
            except OnlineDebugError:
                pass
        raise OnlineDebugRunNotFoundError('在线调试任务不存在或无权访问')

    @classmethod
    async def get_authorized_run(cls, run_id, owner_id, is_superuser):
        if not re.fullmatch(r'[0-9a-f]{32}', run_id):
            raise OnlineDebugRunNotFoundError('在线调试任务不存在或无权访问')
        return await cls.authorize_record(await cls.get_run(run_id), owner_id, is_superuser)

    @classmethod
    async def get_authorized_latest(cls, skill_id, owner_id, is_superuser, *,
                                    skill_version_id: int | None = None, build_id: str | None = None):
        from tortoise.expressions import Q, Subquery
        from applications.user.models.user_model import User
        from applications.wrq.agent.models.agent_model import SkillDebugRun

        query = OnlineDebugRunModel.filter(skill_id=skill_id)
        links = SkillDebugRun.filter(skill_id=skill_id)
        # 先限定版本再取最新任务，避免其他版本的记录遮住当前任务。
        if skill_version_id is not None or build_id is not None:
            if skill_version_id is not None:
                links = links.filter(skill_version_id=skill_version_id)
            if build_id is not None:
                links = links.filter(build_id=build_id)
            query = query.filter(run_id__in=Subquery(links.values('run_id')))
        if not is_superuser:
            owner = await User.get(id=owner_id)
            legacy = links.filter(create_user_login_name=owner.username).values('run_id')
            query = query.filter(Q(owner_id=owner_id) | (Q(owner_id__isnull=True) & Q(run_id__in=Subquery(legacy))))
        record = await query.order_by('-id').first()
        if record is None:
            raise OnlineDebugRunNotFoundError('该技能暂无可访问的调试任务')
        return await cls.authorize_record(record, owner_id, is_superuser)

    @classmethod
    async def get_document_path(
        cls,
        run_id: str,
        owner_id: int,
        is_superuser: bool,
        filename: str | None = None,
    ) -> tuple[Path, str, str]:
        """校验任务状态、权限和有效期后返回指定结果文件路径。"""
        record = await cls.get_authorized_run(run_id, owner_id, is_superuser)
        if record.status != "completed":
            raise OnlineDebugError("调试任务尚未完成，暂不能下载结果文档")
        # 使用与数据库过期时间一致的时区，兼容带时区及不带时区的时间。
        if record.expires_at is not None and record.expires_at <= datetime.now(record.expires_at.tzinfo):
            raise OnlineDebugError("调试结果文档已过期，请重新运行调试")
        if not record.result_file_path:
            raise OnlineDebugError("调试任务未保存结果目录信息")

        # 任务表只存运行目录；真正下载时仍使用元数据校验文件归属和文件名。
        document = await asyncio.to_thread(
            OnlineDebugService().get_document,
            run_id,
            owner_id,
            is_superuser,
            filename,
        )
        return document.file_path, document.filename, document.media_type

    @classmethod
    async def as_response(cls, record: OnlineDebugRunModel) -> dict[str, Any]:
        """将任务记录转换为前端可直接展示的安全响应，不泄露服务端文件路径。"""
        response: dict[str, Any] = {
            "run_id": record.run_id,
            "skill_id": record.skill_id,
            "debugger": record.debugger,
            "status": record.status,
            "started_at": cls._format_datetime(record.started_at),
            "finished_at": cls._format_datetime(record.finished_at),
            "error_message": (cls._get_public_error_message(record.error_message)
                              if record.status == "failed" and record.error_message else None),
        }
        if record.status == "completed":
            expires_at = cls._format_datetime(record.expires_at)
            # 文件清单以结果目录 metadata.json 为准；单个结果同样以长度为 1 的数组返回。
            try:
                documents = await asyncio.to_thread(
                    OnlineDebugService().get_documents,
                    record.run_id,
                    0,
                    True,
                )
                response["documents"] = [
                    document.as_response(record.run_id, expires_at or "") for document in documents
                ]
            except OnlineDebugError:
                response["documents"] = []
        return response

    @staticmethod
    def _format_datetime(value: datetime | None) -> str | None:
        """将数据库时间转换为 ISO 8601 字符串，空值保持为空。"""
        return value.isoformat() if value is not None else None

    @staticmethod
    def _get_public_error_message(detail: str) -> str:
        """将模型服务的临时不可用错误转换为前端统一提示。"""
        final_error = detail.partition('；模型失败尝试：')[0].partition('；CCR 切换直连原因：')[0]
        status = re.search(r'\bHTTP (\d{3})\b', final_error)
        if 'OpenAI Agents SDK' in final_error and status and status[1] in {'429', '500', '504'}:
            return '模型不可用，请稍后再试'
        return detail[:2000] or "在线调试执行失败"
