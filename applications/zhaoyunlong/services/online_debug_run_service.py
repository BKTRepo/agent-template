"""开发者中心在线调试任务的创建、后台执行和查询服务。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import shutil
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from applications.zhaoyunlong.models.online_debug_run_model import OnlineDebugRun as OnlineDebugRunModel
from configure import LOGGER
from services.sandbox_handoff import HandoffPending, claim, save_json
from services.generation_errors import public_debug_error
from services.sandbox_agents import safe_error_text

from .debug_retry import DebugRetries, RETRY_DELAYS
from .online_debug_service import (
    MAX_DEBUG_ERROR_CHARS, OnlineDebugError, OnlineDebugService,
)


class OnlineDebugRunNotFoundError(OnlineDebugError):
    """请求的在线调试任务不存在。"""


class OnlineDebugRunService:
    """共享卷保存待执行输入，数据库决定任务是否仍有效。"""

    _tasks: dict[str, asyncio.Task] = {}

    @staticmethod
    def stage(run_id, payload, owner_id):
        """Stage immutable validated files outside all mounts before publishing the queue row."""
        if not re.fullmatch('[a-f0-9]{32}', run_id):
            raise OnlineDebugError('调试任务编号格式不正确')
        service = OnlineDebugService()
        service._validate_payload(payload)
        job = service.data_dir / '.jobs' / run_id
        job.mkdir(mode=0o700, parents=True)
        try:
            source = job / 'source'
            source.mkdir(mode=0o700)
            service._write_input(source, payload, refresh_routes=True)
            save_json(job / 'job.json', {'owner': owner_id, 'skill': int(payload['skill_id']),
                                         'knowledge': bool(payload.get('_knowledge_token'))})
        except BaseException:
            shutil.rmtree(job, ignore_errors=True)
            raise

    @classmethod
    def start(cls, run_id):
        if run_id in cls._tasks:
            return
        work = asyncio.create_task(cls._claim(run_id), name=f'online-debug-{run_id}')
        cls._tasks[run_id] = work
        work.add_done_callback(lambda _: cls._tasks.pop(run_id, None))

    @classmethod
    async def resume_tasks(cls):
        root = OnlineDebugService().data_dir / '.jobs'
        for path in root.glob('*/job.json'):
            if re.fullmatch('[a-f0-9]{32}', path.parent.name) and not path.parent.is_symlink():
                cls.start(path.parent.name)

    @classmethod
    async def _claim(cls, run_id):
        service = OnlineDebugService()
        job = service.data_dir / '.jobs' / run_id
        try:
            with claim(job) as acquired:
                if not acquired:
                    return
                record = await OnlineDebugRunModel.get_or_none(run_id=run_id)
                if not record:
                    # An uncommitted catalog transaction is invisible to other workers.
                    if time.time() - (job / 'job.json').stat().st_mtime > 86400:
                        shutil.rmtree(job)
                    return
                info = json.loads((job / 'job.json').read_text())
                if (record.owner_id, record.skill_id) != (info['owner'], info['skill']):
                    raise OnlineDebugError('调试任务与接管信息不一致')
                if record.status in ('queued', 'running'):
                    await cls._execute(record, service, job, info)
                    await record.refresh_from_db()
                if record.status in ('completed', 'failed'):
                    from applications.wrq.models.knowledge_execution_model import KnowledgeExecution
                    await KnowledgeExecution.filter(run_id=run_id).update(active=False)
                    await cls._cleanup(service, run_id, record.status == 'completed')
                    shutil.rmtree(job)
        except Exception as exc:
            LOGGER.warning('在线调试等待接管: run_id={}, type={}', run_id, type(exc).__name__)

    @staticmethod
    async def _cleanup(service, run_id, keep_result=False):
        session = service.session(run_id)
        await session.remove()
        for path in [session.path.parent] + ([] if keep_result else [service.runs_dir / run_id]):
            if path.exists():
                await asyncio.to_thread(shutil.rmtree, path)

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
        await asyncio.to_thread(cls.stage, run_id, payload, owner_id)
        record = await OnlineDebugRunModel.create(
            skill_id=int(payload["skill_id"]),
            run_id=run_id,
            status="queued",
            debugger=debugger[:64], owner_id=owner_id,
        )
        cls.start(run_id)
        return await cls.as_response(record)

    @staticmethod
    async def _run_sandbox(sandbox, record, payload, model_id, order, retries):
        from applications.chat.services.model_health import ModelReservation
        loads = ModelReservation(model_id, f'debug:{record.run_id}')

        async def refresh_routes(failed):
            async with asyncio.timeout(8):
                return await loads.reselect(failed, sandbox._model_environment)

        async def report(fields):
            try:
                await OnlineDebugRunModel.filter(id=record.id, status='running').update(**fields)
            except Exception as exc:
                LOGGER.warning('调试模型链路记录失败: run_id={}, type={}', record.run_id, type(exc).__name__)

        async with loads:
            await OnlineDebugRunModel.filter(id=record.id, model__isnull=True).update(model=model_id)
            return await sandbox.run(payload, record.owner_id, record.run_id, model_id=model_id,
                                     direct_order=order, on_model_update=report,
                                     refresh_routes=refresh_routes, retries=retries)

    @classmethod
    async def _execute(cls, record, sandbox, job, info):
        run_id = record.run_id
        active = OnlineDebugRunModel.filter(id=record.id, status='running')
        if record.status == 'queued':
            if not await OnlineDebugRunModel.filter(id=record.id, status='queued').update(
                    status='running', started_at=datetime.now(), error_message=None):
                return
        state_path = job / 'retry.json'
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        retries = DebugRetries(state.get('used', 0))
        retries.history = state.get('history', [])
        model_id = state.get('model')
        payload = {}
        result = None
        verified = False
        while True:
            if state.get('discard'):
                # Durable intent precedes cleanup, so a restart cannot replay the failed attempt.
                await cls._cleanup(sandbox, run_id)
                state['discard'] = False
                save_json(state_path, state)
            await asyncio.sleep(max(0, state.get('after', 0) - time.time()))
            if not await active.exists():
                return
            try:
                if result is None:
                    order = None
                    if not sandbox.session(run_id).record:
                        phase = 'select_model'
                        from applications.chat.services.model_health import direct_order, health, select_model
                        samples = await health()
                        alternatives = [s for s in samples if s['model'] != model_id
                                        and s['status'] == 'healthy' and not s['stale']] if model_id else []
                        model_id = await select_model(samples=alternatives or samples, reservation=f'debug:{run_id}')
                        if model_id is None:
                            states = [f'{item["model"]}={item["status"]}' +
                                      (f' (HTTP {item["http_status"]})' if item.get('http_status') else '')
                                      for item in samples[:8]]
                            detail = '、'.join(states) or '没有发现模型'
                            raise OnlineDebugError(f'当前没有可用的健康模型；健康检查记录={detail}')
                        if info['knowledge']:
                            # A new container gets a fresh credential within the original scope
                            # and expiry. A running container retains its existing token.
                            from applications.wrq.models.knowledge_execution_model import KnowledgeExecution
                            token = secrets.token_urlsafe(32)
                            issued = await KnowledgeExecution.filter(
                                run_id=run_id, owner_id=record.owner_id, active=True, expires_at__gt=datetime.now()
                            ).update(token_hash=hashlib.sha256(token.encode()).hexdigest())
                            if not issued:
                                raise OnlineDebugError('知识库运行凭据无效或已过期')
                            payload['_knowledge_token'] = token
                        order = direct_order(samples)
                        state['model'] = model_id
                        save_json(state_path, state)
                    phase = 'run_sandbox'
                    result = await cls._run_sandbox(sandbox, record, payload, model_id, order, retries)
                if not verified:
                    phase = 'verify_knowledge'
                    from applications.wrq.knowledge import verify_evidence
                    await verify_evidence(run_id, payload.get('_knowledge_receipts', []),
                                          required=info['knowledge'])
                    verified = True
                phase = 'save_result'
                finished_at = datetime.now()
                await active.update(status="completed", result_file_path=str(result.result_dir), finished_at=finished_at,
                                    expires_at=finished_at + timedelta(seconds=sandbox.retention_seconds),
                                    error_message=None)
                return
            except HandoffPending:
                raise
            except Exception as exc:
                context = f'运行ID={run_id}；阶段={phase}'
                if model_id:
                    context += f'；选用模型={model_id}'
                detail = str(exc) if isinstance(exc, OnlineDebugError) else f'{type(exc).__name__}：{exc}'
                error = safe_error_text(f'{context}；{detail}', limit=MAX_DEBUG_ERROR_CHARS - 1200,
                                        secrets=(payload.get('_knowledge_token'),))
                if retries.exhausted:
                    break
                delay = RETRY_DELAYS[retries.used]
                retries.record(retries.used + 1, error)
                state = {'after': time.time() + delay, 'discard': result is None, 'model': model_id,
                         'used': retries.used, 'history': retries.history}
                save_json(state_path, state)
        finished_at = datetime.now()
        if retries.history:
            error += '；重试记录：' + '；'.join(retries.history)
        await active.update(status="failed", finished_at=finished_at,
                            expires_at=finished_at + timedelta(seconds=sandbox.retention_seconds),
                            error_message=error[:MAX_DEBUG_ERROR_CHARS])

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

    @staticmethod
    def _files_expired(record: OnlineDebugRunModel) -> bool:
        expiry = record.expires_at
        return expiry is not None and expiry <= datetime.now(expiry.tzinfo)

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
        if cls._files_expired(record):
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
            "error_message": (public_debug_error(record.error_message)
                              if record.status == "failed" and record.error_message else None),
        }
        if record.status == "completed":
            response["result_expired"] = cls._files_expired(record)
            if response["result_expired"]:
                response["documents"] = []
                return response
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
