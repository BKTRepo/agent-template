"""开发者中心在线调试接口：创建任务、查询状态和下载 Skill 生成的结果文件。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError
from starlette.datastructures import UploadFile
from common.skill_resource_limits import MAX_SKILL_UPLOAD_FILES

from applications.user.models.user_model import User
from applications.zhaoyunlong.schemas.online_debug_schema import OnlineModelDebugRequest
from applications.zhaoyunlong.services.online_debug_file_parser import (
    FileParseError,
    extract_mounted_resource,
    extract_uploaded_file,
)
from applications.zhaoyunlong.services.online_debug_run_service import (
    OnlineDebugRunNotFoundError,
    OnlineDebugRunService,
)
from applications.zhaoyunlong.services.online_debug_service import OnlineDebugError
from applications.wrq.agent.services.developer_skill_crud import DeveloperError
from services import DependAuth

realtime_test_case_router = APIRouter()
MAX_DEBUG_DOCUMENTS = 10


@realtime_test_case_router.post(
    "/runs",
    status_code=status.HTTP_202_ACCEPTED,
    summary="创建在线调试任务",
    description="接收 Skill 定义、对话输入和上传文件，创建后台 Docker 沙箱任务并立即返回 run_id。",
    openapi_extra={"requestBody": {"required": True, "content": {
        "multipart/form-data": {"schema": {"type": "object", "required": ["skill_id", "skill_definition"], "properties": {
            "skill_id": {"type": "integer", "description": "当前被调试技能的业务标识"},
            "skill_definition": {"type": "string", "description": "Markdown 格式的 Skill 定义文本"},
            "conversation_input": {"type": "string", "description": "自然语言调试诉求"},
            "documents": {"type": "array", "description": "需求文档文件，最多 10 个", "items": {"type": "string", "format": "binary"}},
            "mounted_resources": {"type": "array", "description": f"已挂载的只读资源，最多 {MAX_SKILL_UPLOAD_FILES} 个", "items": {"type": "string", "format": "binary"}},
        }}},
    }}},
)
async def create_online_debug_run(
    request: Request,
    current_user: User = DependAuth,
) -> dict[str, Any]:
    """【创建调试任务接口】立即返回任务编号，沙箱在后台继续执行。"""
    try:
        payload = await _parse_debug_request(request)
        payload["_identity"] = current_user
        debugger = (current_user.alias or current_user.username).strip()
        return await OnlineDebugRunService.create_and_start(payload, int(current_user.id), debugger)
    except DeveloperError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except (OnlineDebugError, FileParseError, ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@realtime_test_case_router.get(
    "/runs/get",
    summary="查询在线调试任务状态",
    description="根据 run_id 查询任务的 queued、running、completed 或 failed 状态及结果文档信息。",
)
async def get_online_debug_run(
    run_id: str = Query(..., min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$"),
    current_user: User = DependAuth,
) -> dict[str, Any]:
    """【查询调试任务接口】供前端每隔一段时间轮询当前任务状态。"""
    try:
        record = await OnlineDebugRunService.get_authorized_run(
            run_id, int(current_user.id), bool(current_user.is_superuser),
        )
        return await OnlineDebugRunService.as_response(record)
    except OnlineDebugRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@realtime_test_case_router.get(
    "/skills/latest-run",
    summary="查询技能最近一次在线调试任务",
    description="按技能、版本和构建恢复有权访问的最新任务。指定范围内没有任务时返回 404。",
)
async def get_latest_online_debug_run(
    skill_id: int = Query(..., gt=0),
    current_user: User = DependAuth,
    skill_version_id: int | None = Query(None, gt=0),
    build_id: str | None = Query(None, min_length=1, max_length=64),
) -> dict[str, Any]:
    """【查询技能最新任务接口】用于恢复已关闭调试弹窗的展示状态。"""
    try:
        record = await OnlineDebugRunService.get_authorized_latest(
            skill_id, int(current_user.id), bool(current_user.is_superuser),
            skill_version_id=skill_version_id, build_id=build_id,
        )
        return await OnlineDebugRunService.as_response(record)
    except OnlineDebugRunNotFoundError as exc:
        # 首次打开调试窗口没有历史任务是正常状态。前端据 HTTP 404 继续创建
        # 新任务；不能交给全局异常处理器包装成 HTTP 200 的业务失败响应。
        return JSONResponse(status_code=404, content={"status": "failure", "message": str(exc)})


@realtime_test_case_router.get(
    "/runs/document",
    summary="下载在线调试结果文件",
    description="仅当调试任务 completed 时下载结果文件；多个结果时传 filename 下载指定文件。",
)
async def download_online_debug_document(
    run_id: str = Query(..., min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$"),
    filename: str | None = Query(default=None, description="多个结果文件时指定要下载的文件名"),
    current_user: User = DependAuth,
) -> FileResponse:
    """【下载调试结果文件接口】单文件直接下载；多文件按 filename 下载指定文件。"""
    try:
        file_path, filename, media_type = await OnlineDebugRunService.get_document_path(
            run_id,
            int(current_user.id),
            bool(current_user.is_superuser),
            filename,
        )
        return FileResponse(
            path=str(file_path),
            filename=filename,
            media_type=media_type,
        )
    except OnlineDebugRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OnlineDebugError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
async def _parse_debug_request(request: Request) -> dict[str, Any]:
    """解析开发者中心传入的 multipart 在线调试表单。"""
    content_type = request.headers.get("content-type", "").lower()
    if not content_type.startswith("multipart/form-data"):
        raise ValueError("Content-Type 必须为 multipart/form-data")
    form = await request.form(max_files=MAX_DEBUG_DOCUMENTS + MAX_SKILL_UPLOAD_FILES, max_fields=20)
    text_fields = OnlineModelDebugRequest.model_validate({
        "skill_id": _form_text(form.get("skill_id"), "skill_id", required=True),
        "skill_definition": _form_text(form.get("skill_definition"), "skill_definition", required=True),
        "conversation_input": _form_text(form.get("conversation_input"), "conversation_input"),
    }).model_dump()
    return {
        **text_fields,
        "build_id": _form_text(form.get("build_id"), "build_id"),
        "skill_version_id": _form_text(form.get("skill_version_id"), "skill_version_id"),
        # 文档输入来自本次前端上传，必须执行允许格式校验。
        "documents": await _parse_uploads(
            form.getlist("documents"), "documents", MAX_DEBUG_DOCUMENTS, extract_uploaded_file,
        ),
        # 挂载资源已由资源系统管理，保留配置及编译附件的原始字节。
        "mounted_resources": await _parse_uploads(
            form.getlist("mounted_resources"), "mounted_resources", MAX_SKILL_UPLOAD_FILES, extract_mounted_resource,
        ),
    }


def _form_text(value: object, name: str, *, required: bool = False) -> str:
    """读取 multipart 普通文本字段，禁止以文件代替。"""
    if value is None:
        if required:
            raise ValueError(f"缺少必填字段：{name}")
        return ""
    if isinstance(value, UploadFile):
        raise ValueError(f"{name} 必须是文本字段")
    text = str(value)
    if required and not text.strip():
        raise ValueError(f"缺少必填字段：{name}")
    return text


async def _parse_uploads(
    items: list[object],
    name: str,
    limit: int,
    parser: Any,
) -> list[dict[str, str | bytes]]:
    """读取文件并交给对应来源的解析器；文档与已挂载资源采用不同校验策略。"""
    if len(items) > limit:
        raise ValueError(f"{name} 最多上传 {limit} 个文件")
    result: list[dict[str, str | bytes]] = []
    for item in items:
        if not isinstance(item, UploadFile):
            raise ValueError(f"{name} 必须为文件字段")
        try:
            result.append(parser(item.filename or "", await item.read()))
        finally:
            await item.close()
    return result
