"""开发者中心在线调试的 Docker 沙箱服务。"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import quote

from configure import LOGGER, PROJECT_CONFIG
from services.sandbox_handoff import HandoffPending, SandboxSession
from services.model_gateway import default_model, fallback_model_fields, initial_model_fields, sandbox_model_environment
from services.sandbox_agents import safe_error_text

from .debug_artifacts import RESULT_SUFFIXES, OutputScan, download_names, scan_output
from .debug_retry import DebugRetries, RESELECT_PREFIX, RETRY_DELAYS, RETRY_PREFIX, route_plan
from .docker_sandbox import DockerSandboxRunner, SandboxConfig, SandboxResult
from .online_debug_file_parser import MAX_ORIGINAL_RESOURCE_BYTES, ORIGINAL_RESOURCE_SUFFIXES


_RESULT_PREFIX = "SKILL_SANDBOX_RESULT="
_MODEL_FAILURE_PREFIX = "SKILL_SANDBOX_MODEL_FAILURE="
_MODEL_FALLBACK_PREFIX = "SKILL_SANDBOX_MODEL_FALLBACK="
DEFAULT_RESULT_RETENTION_SECONDS = 24 * 60 * 60
MAX_DEBUG_ERROR_CHARS = 15000
_RUN_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")
_RESULT_MEDIA_TYPES = {
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".json": "application/json",
    ".csv": "text/csv; charset=utf-8",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
}


class OnlineDebugError(ValueError):
    """应以 HTTP 422 返回给前端的在线调试校验错误。"""


@dataclass(frozen=True)
class OnlineDebugRun:
    """运行接口成功后返回给前端的安全元数据。"""

    run_id: str
    result_dir: Path
    duration_ms: int
    expires_at: str
    documents: tuple["OnlineDebugDocument", ...]

    def as_response(self) -> dict[str, Any]:
        """转换为运行接口约定的 JSON 响应。"""
        return {
            "run_id": self.run_id,
            "status": "completed",
            "documents": [document.as_response(self.run_id, self.expires_at) for document in self.documents],
            "sandbox": {"duration_ms": self.duration_ms},
        }


@dataclass(frozen=True)
class OnlineDebugDocument:
    """下载接口所需的已授权结果文件信息。"""

    file_path: Path
    filename: str
    size_bytes: int
    media_type: str

    def as_response(self, run_id: str, expires_at: str) -> dict[str, Any]:
        """转换为前端下载文件列表中的单个文件信息。"""
        suffix = f"/runs/document?run_id={quote(run_id)}&filename={quote(self.filename)}"
        return {
            "filename": self.filename,
            "format": Path(self.filename).suffix.removeprefix(".").lower(),
            "size_bytes": self.size_bytes,
            "media_type": self.media_type,
            "download_url": f"/realtime-test-case-gen{suffix}",
            "expires_at": expires_at,
        }


class OnlineDebugService:
    """执行动态 Skill 定义，并在宿主机保存短期可下载的结果文件。"""

    def __init__(self, runner: DockerSandboxRunner | None = None) -> None:
        self.runner = runner or DockerSandboxRunner()
        # 调试结果与在线调试模块放在一起，目录结构为 sandbox_results/runs/{run_id}。
        data_dir = os.environ.get("ZHAOYUNLONG_DEBUG_DATA_DIR")
        self.data_dir = Path(data_dir) if data_dir else Path(__file__).resolve().parents[1] / "sandbox_results"
        self.runs_dir = self.data_dir / "runs"
        self.diagnostics_dir = self.data_dir / "diagnostics"
        self.image = PROJECT_CONFIG.ZHAOYUNLONG_SANDBOX_IMAGE
        self.skill_dir = Path(__file__).resolve().parents[1] / "sandbox" / "online-debug-skill"
        # 默认无限等待模型完成；仅在运维主动配置时才启用沙箱执行超时。
        self.execution_timeout_seconds = self._read_execution_timeout_seconds()
        self.retention_seconds = self._read_retention_seconds()
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    async def run(self, payload: dict[str, Any], owner_id: int, run_id: str,
            *, model_id: str | None = None, direct_order: list[str] | None = None,
            on_model_update: Callable[[dict], Awaitable[None]] | None = None,
            refresh_routes: Callable[[set], Awaitable[dict | None]] | None = None,
            retries: DebugRetries | None = None) -> OnlineDebugRun:
        """启动或接管原任务。临时目录和容器保留到终态落库。"""
        if not _RUN_ID_PATTERN.fullmatch(run_id):
            raise OnlineDebugError("调试任务编号格式不正确")
        run_dir = self.runs_dir / run_id
        work_dir = self.data_dir / ".work" / run_id
        input_dir, output_dir = work_dir / "input", work_dir / "output"
        session = self.session(run_id)
        model_environment = {}
        secrets = (payload.get('_knowledge_token'),)
        phase = 'prepare_sandbox'
        result = skill_result = scan = None
        try:
            previous_retries = retries.used if retries else 0
            skill_dir = self.skill_dir
            if not session.record:
                model_environment = await asyncio.to_thread(self._model_environment, model_id, direct_order=direct_order)
                secrets += (model_environment.get('OPENAI_API_KEY'), model_environment.get('AGENT_FALLBACK_API_KEY'))
                if not (self.skill_dir / 'run.py').is_file():
                    raise OnlineDebugError("在线调试容器入口文件不完整")
                # No launch marker means only the staging step could have been interrupted.
                if work_dir.exists():
                    await asyncio.to_thread(shutil.rmtree, work_dir)
                input_dir.mkdir(mode=0o700, parents=True)
                output_dir.mkdir(mode=0o700)
                skill_dir = await asyncio.to_thread(self._stage, work_dir, input_dir, payload,
                                                    previous_retries, refresh_routes is not None)
                if payload.get('_knowledge_token'):
                    model_environment['KNOWLEDGE_RUN_TOKEN'] = payload['_knowledge_token']
                    model_environment['KNOWLEDGE_SEARCH_URL'] = os.environ.get('KNOWLEDGE_SEARCH_URL', 'http://host.docker.internal:8519/skills/knowledge/search')
            phase = 'sandbox_execution'
            if on_model_update and model_environment:
                await on_model_update(initial_model_fields(model_environment))
            fallback_count = 0

            async def on_stdout_line(line):
                nonlocal fallback_count
                if refresh_routes and retries and line.startswith(RESELECT_PREFIX):
                    try:
                        event = json.loads(line.removeprefix(RESELECT_PREFIX))
                    except (ValueError, RecursionError):
                        return
                    number = event.get('number') if isinstance(event, dict) else None
                    if type(number) is not int or not previous_retries < number == retries.used:
                        return
                    path = input_dir / f'retry-route-{number}.json'
                    if path.exists() or not isinstance(event.get('failed'), list):
                        return
                    failed = {tuple(pair) for pair in event['failed'] if isinstance(pair, list)
                              and len(pair) == 2 and pair[0] in ('direct', 'ccr') and isinstance(pair[1], str)}
                    try:
                        environment = await refresh_routes(failed)
                        plan = route_plan(environment) if environment else {'unavailable': True}
                    except Exception as exc:
                        LOGGER.warning('调试重选模型失败，重新使用已有候选: run_id={}, type={}', run_id, type(exc).__name__)
                        plan = {}
                    # 沙箱只能读挂载目录。原子替换避免读到尚未写完的 JSON。
                    temporary = path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(plan), encoding='utf-8')
                    temporary.replace(path)
                    return
                if retries is not None and line.startswith(RETRY_PREFIX):
                    try:
                        event = json.loads(line.removeprefix(RETRY_PREFIX))
                    except (ValueError, RecursionError):
                        return
                    if isinstance(event, dict) and isinstance(event.get('reason'), str):
                        retries.record(event.get('number'), safe_error_text(event['reason'], secrets=secrets))
                    return
                if not on_model_update or not line.startswith(_MODEL_FALLBACK_PREFIX):
                    return
                try:
                    event = json.loads(line.removeprefix(_MODEL_FALLBACK_PREFIX))
                except (ValueError, RecursionError):
                    return
                fields = fallback_model_fields(event, fallback_count, secrets=secrets)
                if fields:
                    fallback_count = fields['fallback_count']
                    await on_model_update(fields)

            result = await self.runner.run(SandboxConfig(
                skill_dir=skill_dir,
                input_dir=input_dir,
                output_dir=output_dir,
                command=("python", "run.py"),
                image=self.image,
                environment=model_environment,
                network=os.environ.get('PLATFORM_SANDBOX_NETWORK', 'bridge'),
                timeout_seconds=self.execution_timeout_seconds,
                on_stdout_line=on_stdout_line if on_model_update or retries else None,
                retry_wait_seconds=(lambda: sum(RETRY_DELAYS[previous_retries:retries.used])) if retries else None,
            ), session)
            _, skill_result = self._extract_skill_result(result.stdout)
            if result.status != 'succeeded' or (skill_result and skill_result.get('status') == 'failed'):
                if (result.status == 'failed' and skill_result and
                        skill_result.get('phase') == 'validate_artifacts'):
                    phase = 'validate_artifacts'
                    raise OnlineDebugError(skill_result.get('error') or '沙箱产物校验失败')
                raise OnlineDebugError(self._result_error(result, skill_result))
            if skill_result is None:
                info = self._result_error(result, skill_result)
                raise OnlineDebugError(f'容器未按在线调试协议返回执行结果；{info}')
            phase = 'validate_artifacts'
            scan = await asyncio.to_thread(scan_output, output_dir)
            documents = self._collect_documents(output_dir, scan=scan)
            summary = skill_result.get('summary', {})
            payload['_knowledge_search_ids'] = summary.get('knowledge_search_ids', [])
            payload['_knowledge_receipts'] = summary.get('knowledge_receipts', [])
            phase = 'persist_artifacts'
            run_dir.mkdir(mode=0o700, exist_ok=True)
            documents = await asyncio.to_thread(self._persist_result_files, documents, run_dir)
            expires_at = time.time() + self.retention_seconds
            self._write_metadata(run_dir, run_id, owner_id, result, documents, expires_at)
            return OnlineDebugRun(
                run_id=run_id, result_dir=run_dir, duration_ms=result.duration_ms,
                expires_at=self._format_timestamp(expires_at), documents=documents,
            )
        except HandoffPending:
            raise
        except Exception as exc:
            detail = str(exc) if isinstance(exc, OnlineDebugError) else f'{type(exc).__name__}：{exc}'
            if phase == 'validate_artifacts' and skill_result:
                summary = skill_result.get('summary')
                if isinstance(summary, dict) and isinstance(summary.get('artifact_repairs'), int):
                    detail += f"；文件补救 {summary['artifact_repairs']} 次"
            detail = safe_error_text(detail, limit=MAX_DEBUG_ERROR_CHARS - 512, secrets=secrets)
            try:
                self._write_failure_diagnostics(run_id, phase, detail, result, skill_result,
                                                output_dir, scan, secrets)
            except Exception as diagnostic_error:
                LOGGER.warning('在线调试诊断记录失败: run_id={}, type={}', run_id, type(diagnostic_error).__name__)
            raise OnlineDebugError(f'步骤={phase}；{detail}') from exc

    def session(self, run_id):
        return SandboxSession(self.data_dir / '.work' / run_id, f'online-debug-{run_id}')

    def _stage(self, work_dir, input_dir, payload, previous_retries, refresh_routes):
        if previous_retries:
            # 同一 run_id 重建沙箱时，只保留最终失败现场。中间错误已存入重试记录。
            (self.diagnostics_dir / f'{run_id}.json').unlink(missing_ok=True)
        source = self.data_dir / '.jobs' / work_dir.name / 'source'
        shutil.copytree(source, input_dir, dirs_exist_ok=True)
        request = input_dir / 'online-debug-request.json'
        data = json.loads(request.read_text())
        data.update(retries_used=previous_retries, refresh_routes=refresh_routes)
        request.write_text(json.dumps(data, ensure_ascii=False), encoding='utf8')
        runtime = Path(__file__).resolve().parents[3] / 'services' / 'sandbox_agents.py'
        shutil.copyfile(runtime, input_dir / 'keenrobot_sandbox_agents.py')
        shutil.copyfile(Path(__file__).with_name('debug_artifacts.py'), input_dir / 'keenrobot_debug_artifacts.py')
        shutil.copyfile(Path(__file__).with_name('debug_retry.py'), input_dir / 'keenrobot_debug_retry.py')
        skill_dir = self.skill_dir
        if os.environ.get('DOCKER_SHARED_HOST_DIR'):
            skill_dir = work_dir / 'skill'
            shutil.copytree(self.skill_dir, skill_dir)
        if payload.get('_knowledge_token'):
            bridge = Path(__file__).resolve().parents[2] / 'wrq' / 'knowledge_mcp.py'
            shutil.copyfile(bridge, input_dir / 'knowledge_mcp.py')
        return skill_dir

    def get_document(
        self, run_id: str, owner_id: int, is_superuser: bool, filename: str | None = None,
    ) -> OnlineDebugDocument:
        """校验归属和有效期后，返回指定文件；未指定时返回首个结果文件。"""
        documents = self.get_documents(run_id, owner_id, is_superuser)
        if filename is None:
            return documents[0]
        for document in documents:
            if document.filename == filename:
                return document
        raise OnlineDebugError("指定的调试结果文档不存在")

    def get_documents(self, run_id: str, owner_id: int, is_superuser: bool) -> tuple[OnlineDebugDocument, ...]:
        """校验归属和有效期后，返回该次调试生成的全部结果文件。"""
        self.cleanup_expired_runs()
        if not _RUN_ID_PATTERN.fullmatch(run_id):
            raise OnlineDebugError("调试结果编号格式不正确")
        run_dir = self.runs_dir / run_id
        metadata = self._read_metadata(run_dir)
        if not is_superuser and metadata.get("owner_id") != owner_id:
            raise OnlineDebugError("无权下载该调试结果文档")
        expires_at = metadata.get("expires_at")
        if not isinstance(expires_at, (int, float)) or expires_at <= time.time():
            shutil.rmtree(run_dir, ignore_errors=True)
            raise OnlineDebugError("调试结果文档已过期，请重新运行调试")
        return self._documents_from_metadata(run_dir, metadata)

    @staticmethod
    def _collect_documents(output_dir: Path, *, scan: OutputScan | None = None) -> tuple[OnlineDebugDocument, ...]:
        """校验 Skill 自主生成的一个或多个最终文件。"""
        scan = scan or scan_output(output_dir)
        if error := scan.validation_error():
            raise OnlineDebugError(error)
        documents: list[OnlineDebugDocument] = []
        for file_path, size, name in download_names(scan.files):
            documents.append(OnlineDebugDocument(
                file_path=file_path,
                filename=name,
                size_bytes=size,
                media_type=OnlineDebugService._media_type(file_path),
            ))
        return tuple(documents)

    def _write_failure_diagnostics(self, run_id, phase, detail, result, skill_result, output_dir, scan, secrets):
        """仅保存受限的排查信息，不把回复片段、工作文件或目录清单放进下载接口。"""
        def redact(text, limit=512):
            value = safe_error_text(str(text), limit=limit, secrets=secrets)
            return re.sub(r'(?i)(password|api[_-]?key|token|密码|密钥)["\s]*[:=：]\s*["\x27]?[^\s,，"\x27]+',
                          r'\1=[REDACTED]', value)

        def relative(path):
            return redact('/output/' + path.relative_to(output_dir).as_posix())

        report = {
            'run_id': run_id, 'phase': phase, 'error': redact(detail, 2000),
            'expires_at': time.time() + self.retention_seconds,
        }
        if result:
            report.update(container=result.container_name, exit_code=result.exit_code, duration_ms=result.duration_ms)
        if skill_result:
            summary = skill_result.get('summary')
            if isinstance(summary, dict):
                for key in ('model', 'model_route', 'num_turns', 'tool_seen', 'artifact_repairs', 'result_file_count'):
                    value = summary.get(key)
                    if isinstance(value, (int, str)):
                        report[key] = redact(value) if isinstance(value, str) else value
            report['reply_excerpt'] = redact(skill_result.get('model_output') or '')
        try:
            scan = scan or scan_output(output_dir)
            report['files'] = [{'path': relative(path), 'bytes': size} for path, size in scan.files]
            report['filtered_count'] = scan.rejected_count
            report['filtered'] = [{'path': relative(path), 'bytes': size, 'reason': reason}
                                  for path, size, reason in scan.rejected]
        except OSError as exc:
            report['scan_error'] = type(exc).__name__
        self.diagnostics_dir.mkdir(mode=0o700, exist_ok=True)
        target = self.diagnostics_dir / f'{run_id}.json'
        with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)

    def _write_metadata(
        self, run_dir: Path, run_id: str, owner_id: int, result: SandboxResult,
        documents: tuple[OnlineDebugDocument, ...], expires_at: float,
    ) -> None:
        """只保存下载和权限校验所需的最小运行元数据。"""
        metadata = {
            "run_id": run_id, "owner_id": owner_id, "created_at": self._format_timestamp(time.time()),
            "expires_at": expires_at, "duration_ms": result.duration_ms,
            "documents": [
                {
                    "filename": document.filename,
                    "size_bytes": document.size_bytes,
                    "media_type": document.media_type,
                }
                for document in documents
            ],
        }
        (run_dir / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
        )

    @staticmethod
    def _persist_result_files(
        documents: tuple[OnlineDebugDocument, ...], run_dir: Path,
    ) -> tuple[OnlineDebugDocument, ...]:
        """将已校验的容器输出复制到最终 run_id 目录，并返回最终路径信息。"""
        persisted: list[OnlineDebugDocument] = []
        for document in documents:
            target = run_dir / document.filename
            # 文件名在校验阶段已限定为普通文件名，且 run_dir 为本次新建目录。
            shutil.copyfile(document.file_path, target)
            persisted.append(OnlineDebugDocument(
                file_path=target,
                filename=document.filename,
                size_bytes=document.size_bytes,
                media_type=document.media_type,
            ))
        return tuple(persisted)

    def _read_metadata(self, run_dir: Path) -> dict[str, Any]:
        """读取并校验运行目录内的元数据，避免使用任何外部路径。"""
        try:
            value = json.loads((run_dir / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OnlineDebugError("调试结果不存在或元数据已损坏") from exc
        if not isinstance(value, dict):
            raise OnlineDebugError("调试结果元数据格式不正确")
        return value

    def stored_run_ids(self) -> list[str]:
        """仅列出磁盘上仍有结果目录或诊断文件的任务。"""
        ids = {path.name for path in self.runs_dir.iterdir()
               if _RUN_ID_PATTERN.fullmatch(path.name) and path.is_dir() and not path.is_symlink()}
        ids.update(path.stem for path in self.diagnostics_dir.glob('*.json')
                   if _RUN_ID_PATTERN.fullmatch(path.stem))
        return list(ids)

    def cleanup_expired_runs(self, protected: set[str] | None = None) -> set[str]:
        """按文件元数据清理过期文件，跳过调度器已确认仍在执行或未到期的任务。"""
        protected = protected or set()
        now = time.time()
        deleted_run_ids: set[str] = set()
        for path in self.diagnostics_dir.glob('*.json'):
            if path.stem in protected or not _RUN_ID_PATTERN.fullmatch(path.stem):
                continue
            try:
                if path.stat().st_mtime + self.retention_seconds <= now:
                    path.unlink(missing_ok=True)
            except OSError:
                LOGGER.warning('在线调试诊断清理失败: run_id={}', path.stem)
        for run_dir in self.runs_dir.iterdir():
            if (run_dir.name in protected or not _RUN_ID_PATTERN.fullmatch(run_dir.name)
                    or run_dir.is_symlink() or not run_dir.is_dir()):
                continue
            try:
                metadata = json.loads((run_dir / "metadata.json").read_text(encoding="utf-8"))
                expires_at = metadata.get("expires_at") if isinstance(metadata, dict) else None
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(expires_at, (int, float)) and expires_at <= now:
                shutil.rmtree(run_dir, ignore_errors=True)
                if not run_dir.exists():
                    deleted_run_ids.add(run_dir.name)
        return deleted_run_ids

    def remove_run_directories(self, run_ids: Iterable[str]) -> set[str]:
        """按任务表中已过期的任务编号删除结果目录，避免表和目录的过期时间不一致。"""
        deleted_run_ids: set[str] = set()
        for run_id in set(run_ids):
            if not _RUN_ID_PATTERN.fullmatch(run_id):
                continue
            try:
                (self.diagnostics_dir / f'{run_id}.json').unlink(missing_ok=True)
            except OSError:
                LOGGER.warning('在线调试诊断清理失败: run_id={}', run_id)
            run_dir = self.runs_dir / run_id
            if not run_dir.is_dir():
                continue
            shutil.rmtree(run_dir, ignore_errors=True)
            if not run_dir.exists():
                deleted_run_ids.add(run_id)
        return deleted_run_ids

    @staticmethod
    def _documents_from_metadata(run_dir: Path, metadata: dict[str, Any]) -> tuple[OnlineDebugDocument, ...]:
        """从元数据还原并校验 Skill 生成的结果文件。"""
        values = metadata.get("documents")
        if not isinstance(values, list):
            raise OnlineDebugError("调试结果元数据格式不正确")
        documents: list[OnlineDebugDocument] = []
        for value in values:
            if not isinstance(value, dict):
                raise OnlineDebugError("调试结果元数据格式不正确")
            filename = value.get("filename")
            if (
                not isinstance(filename, str)
                or not OnlineDebugService._is_plain_filename(filename)
                or Path(filename).suffix.lower() not in RESULT_SUFFIXES
            ):
                raise OnlineDebugError("调试结果文件名不合法")
            document = run_dir / filename
            if not document.is_file() or document.stat().st_size == 0:
                raise OnlineDebugError("调试结果文档不存在或已损坏")
            size_bytes = value.get("size_bytes")
            media_type = value.get("media_type")
            documents.append(OnlineDebugDocument(
                file_path=document,
                filename=filename,
                size_bytes=size_bytes if isinstance(size_bytes, int) and size_bytes >= 0 else document.stat().st_size,
                media_type=media_type if isinstance(media_type, str) and media_type else OnlineDebugService._media_type(document),
            ))
        if not documents:
            raise OnlineDebugError("调试结果文档不存在或已损坏")
        return tuple(documents)

    @staticmethod
    def _media_type(file_path: Path) -> str:
        """返回下载响应使用的安全媒体类型，未知格式退回通用二进制下载。"""
        return _RESULT_MEDIA_TYPES.get(
            file_path.suffix.lower(),
            mimetypes.guess_type(file_path.name)[0] or "application/octet-stream",
        )

    @staticmethod
    def _is_plain_filename(value: str) -> bool:
        """同时按 Windows 和 POSIX 路径规则判断值是否为普通文件名。"""
        return bool(value) and (
            PurePosixPath(value).name == value
            and PureWindowsPath(value).name == value
        )

    @staticmethod
    def _read_execution_timeout_seconds() -> float | None:
        """读取可选的执行超时；未设置或设为 0 时无限等待模型完成。"""
        raw_value = os.environ.get("ZHAOYUNLONG_SANDBOX_TIMEOUT_SECONDS", "").strip()
        if not raw_value or raw_value == "0":
            return None
        try:
            value = float(raw_value)
        except ValueError as exc:
            raise OnlineDebugError("ZHAOYUNLONG_SANDBOX_TIMEOUT_SECONDS 必须是数字") from exc
        if value <= 0:
            raise OnlineDebugError("ZHAOYUNLONG_SANDBOX_TIMEOUT_SECONDS 必须大于 0 或设为 0")
        return value

    @staticmethod
    def _read_retention_seconds() -> int:
        """读取结果保留时长；范围限制为 1 小时到 7 天。"""
        raw_value = os.environ.get("ZHAOYUNLONG_DEBUG_RESULT_RETENTION_SECONDS", "").strip()
        if not raw_value:
            return DEFAULT_RESULT_RETENTION_SECONDS
        try:
            value = int(raw_value)
        except ValueError as exc:
            raise OnlineDebugError("ZHAOYUNLONG_DEBUG_RESULT_RETENTION_SECONDS 必须是整数") from exc
        if not 3600 <= value <= 7 * 24 * 60 * 60:
            raise OnlineDebugError("调试结果保留时长必须介于 3600 秒和 604800 秒之间")
        return value

    @staticmethod
    def _result_error(result: SandboxResult, skill_result: dict[str, Any] | None) -> str:
        """保留沙箱报告的原因，兼容只向 stderr 写错误的旧入口。"""
        context = (f'容器={result.container_name}，状态={result.status}，退出码={result.exit_code}，'
                   f'耗时={result.duration_ms} ms')
        detail = (skill_result or {}).get('error')
        if not isinstance(detail, str) or not detail.strip():
            detail = result.error
            if not detail:
                lines = result.stderr.strip().splitlines()
                docker_error = next((line for line in lines if line.startswith(('docker:', 'Error response from daemon:'))), '')
                detail = docker_error or (lines[-1] if lines else '')
        message = f'{context}；{detail}' if detail else context
        attempts = OnlineDebugService._format_failed_model_attempts(result.stdout)
        if attempts:
            message += '；模型失败尝试：' + '；'.join(attempts)
        return message

    @staticmethod
    def _format_failed_model_attempts(stdout: str) -> list[str]:
        attempts = {}
        for line in stdout.splitlines():
            if not line.startswith(_MODEL_FAILURE_PREFIX):
                continue
            try:
                event = json.loads(line.removeprefix(_MODEL_FAILURE_PREFIX))
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            number, route = event.get('attempt'), event.get('route')
            model, duration_ms, error = event.get('model'), event.get('duration_ms'), event.get('error')
            if (not isinstance(number, int) or number < 1 or route not in ('ccr', 'direct')
                    or not isinstance(model, str) or not isinstance(duration_ms, int) or not isinstance(error, str)):
                continue
            label = 'CCR' if route == 'ccr' else '直连'
            # Docker 超时后再次收集 stdout 可能带回相同事件。
            attempts[number] = f'#{number} {label} 模型={model}，耗时={duration_ms} ms，{error}'
        return [attempts[number] for number in sorted(attempts)]

    @staticmethod
    def _validate_payload(payload: dict[str, Any]) -> None:
        """校验 API 模型之外仍需保障的总量和必要输入约束。"""
        definition = payload.get("skill_definition")
        conversation = str(payload.get("conversation_input", "")).strip()
        documents, resources = payload.get("documents", []), payload.get("mounted_resources", [])
        if not isinstance(definition, str) or not definition.strip():
            raise OnlineDebugError("skill_definition 必须是非空 Markdown 文本")
        if len(definition) > 100_000:
            raise OnlineDebugError("skill_definition 不能超过 100000 个字符")
        if not isinstance(documents, list) or not isinstance(resources, list):
            raise OnlineDebugError("documents 和 mounted_resources 必须是数组")
        if not conversation and not documents:
            raise OnlineDebugError("至少提供对话输入或一份文档输入文件")

    def _write_input(self, input_dir: Path, payload: dict[str, Any], retries_used: int = 0,
                     *, refresh_routes: bool = False) -> None:
        """将前端文本安全写为容器可读取、不可修改的输入文件。"""
        # 本次文档输入已在接口层按允许格式解析，保留格式检查作为服务层兜底。
        document_paths = self._write_text_files(
            input_dir / "documents", payload["documents"], "文档", validate_text_suffix=True,
        )
        # 已挂载资源由资源系统负责格式管理；保留指定附件的原始字节。
        resource_dir = input_dir / "resources"
        if "_packaged_resources" in payload:
            resource_paths = self._write_packaged_resources(resource_dir, payload["_packaged_resources"])
        else:
            resource_paths = self._write_text_files(
                resource_dir, payload["mounted_resources"], "挂载资源", validate_text_suffix=False,
            )
        (input_dir / "online-debug-request.json").write_text(json.dumps({
            "retries_used": retries_used,
            "refresh_routes": refresh_routes,
            "skill_definition": payload["skill_definition"],
            "conversation_input": str(payload.get("conversation_input", "")).strip(),
            "document_paths": document_paths, "resource_paths": resource_paths,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _write_packaged_resources(directory: Path, resources: list[dict[str, str | bytes]]) -> list[str]:
        """Restore original relative paths from the server's verified build."""
        from applications.wrq.agent.services.skill_package_builder import safe_relative_path

        root = directory.resolve()
        paths = []
        for item in resources:
            try:
                target = directory / safe_relative_path(item["relative_path"])
                if not target.resolve().is_relative_to(root):
                    raise ValueError("附件路径超出挂载目录")
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(item["content"])
            except (OSError, ValueError) as exc:
                raise OnlineDebugError(f"技能附件路径无效或冲突：{item['relative_path']}") from exc
            paths.append(target.relative_to(directory.parent).as_posix())
        return paths

    @staticmethod
    def _write_text_files(
        directory: Path,
        items: list[Any],
        label: str,
        *,
        validate_text_suffix: bool,
    ) -> list[str]:
        """写入已解析文本或原样附件，禁止路径穿越和同名覆盖。"""
        paths: list[str] = []
        total_size = 0
        original_size = 0
        for item in items:
            if not isinstance(item, dict):
                raise OnlineDebugError(f"{label}中的每项必须是对象")
            filename = str(item.get("filename", ""))
            content = item.get("content", "")
            if not OnlineDebugService._is_plain_filename(filename):
                raise OnlineDebugError(f"{label}文件名不合法")
            if validate_text_suffix and Path(filename).suffix.lower() not in {".md", ".txt", ".json"}:
                raise OnlineDebugError(f"{label}必须是已解析的 Markdown、TXT 或 JSON 文本")
            if isinstance(content, bytes):
                if validate_text_suffix or Path(filename).suffix.lower() not in ORIGINAL_RESOURCE_SUFFIXES:
                    raise OnlineDebugError(f"{label}文件格式不受支持：{filename}")
                original_size += len(content)
                if not content or original_size > MAX_ORIGINAL_RESOURCE_BYTES:
                    raise OnlineDebugError(f"{label}附件不能为空，原文件合计不能超过 50 MB")
                data = content
            else:
                text = str(content)
                if len(text) > 500_000:
                    raise OnlineDebugError(f"{label}文件过大：{filename}")
                total_size += len(text)
                if total_size > 1_000_000:
                    raise OnlineDebugError(f"{label}总长度不能超过 1000000 个字符")
                data = text.encode("utf-8")
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / filename
            if target.exists():
                raise OnlineDebugError(f"{label}文件名重复：{filename}")
            target.write_bytes(data)
            # 宿主机在 Windows 时 Path 字符串会生成反斜杠；容器内始终按 POSIX 路径读取。
            paths.append(target.relative_to(directory.parent).as_posix())
        return paths

    @staticmethod
    def _model_environment(model_id: str | None = None, *, direct_order: list[str] | None = None) -> dict[str, str]:
        """在线调试与悬浮对话台使用同一套网关和默认模型配置。"""
        try:
            return sandbox_model_environment(model_id or default_model(), direct_order=direct_order)
        except RuntimeError as exc:
            raise OnlineDebugError(str(exc)) from exc

    @staticmethod
    def _extract_skill_result(stdout: str) -> tuple[str, dict[str, Any] | None]:
        """提取并移除容器入口约定的单行 JSON 结果。"""
        lines = stdout.splitlines(keepends=True)
        for index in range(len(lines) - 1, -1, -1):
            line = lines[index].strip()
            if not line.startswith(_RESULT_PREFIX):
                continue
            try:
                value = json.loads(line.removeprefix(_RESULT_PREFIX))
            except json.JSONDecodeError:
                return stdout, None
            if isinstance(value, dict):
                return "".join(lines[:index] + lines[index + 1:]), value
        return stdout, None

    @staticmethod
    def _format_timestamp(timestamp: float) -> str:
        """使用 ISO 8601 UTC 时间串返回创建和过期时间。"""
        return datetime.fromtimestamp(timestamp, UTC).isoformat()
