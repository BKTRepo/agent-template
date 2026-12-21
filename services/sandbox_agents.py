"""OpenAI Agents SDK runtime staged into the existing per-task Docker sandbox."""
import asyncio
import ctypes
import json
import math
import os
import re
import signal
import time
from collections import deque
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from pathlib import Path

import httpcore
import httpx
from agents import Model, ModelSettings, OpenAIChatCompletionsModel, function_tool, set_tracing_disabled
from agents.tool_context import ToolContext
from openai import APIConnectionError, APIError, AsyncOpenAI

DEFAULT_MODEL_OUTPUT_TOKENS = 120000
_TOOL_OUTPUT_LIMIT = 32000
_DIRECT_MODEL_ERRORS = frozenset({
    'model_not_found', 'model_not_supported', 'model_not_available',
    'model_unavailable', 'model_overloaded', 'model_rate_limit_exceeded',
})
_TRANSPORT_EXCEPTIONS = (httpx.TransportError, httpcore.TimeoutException, httpcore.NetworkError, httpcore.ProtocolError)
_TRANSPORT_ERRORS = {
    'ConnectTimeout': '连接模型地址超时',
    'ReadTimeout': '等待模型响应数据超时',
    'WriteTimeout': '向模型发送请求超时',
    'PoolTimeout': '等待可用 HTTP 连接超时',
    'ConnectError': '无法建立连接',
    'ReadError': '读取响应时连接中断',
    'WriteError': '发送请求时连接中断',
    'RemoteProtocolError': '对端提前关闭连接或返回了无效的 HTTP 响应',
}


def positive_setting(name, default, parse=int):
    value = os.environ.get(name, '').strip()
    try:
        result = parse(value) if value else default
        if not math.isfinite(result) or result <= 0:
            raise ValueError
    except (ValueError, OverflowError):
        raise RuntimeError(f'{name} 必须是正数') from None
    return result


def gateway_unavailable(error):
    status = getattr(error, 'status_code', None)
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
    return status in {502, 503, 504} or isinstance(
        error, (APIConnectionError, httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError))


def direct_model_unavailable(error):
    if gateway_unavailable(error):
        return True
    status = getattr(error, 'status_code', None)
    if status in {408, 500}:
        return True
    code = getattr(error, 'code', None)
    return status in {None, 400, 404, 429} and isinstance(code, str) and code in _DIRECT_MODEL_ERRORS


async def _remove_bearer(request):
    # SDK 2.48 对默认头中的 omit 仍做鉴权检查，在实际发送前移除占位头。
    request.headers.pop('Authorization', None)


def openai_client(config, *, direct=False, read_timeout=None):
    prefix = 'AGENT_FALLBACK_' if direct else 'OPENAI_'
    base, key = config[prefix + 'BASE_URL'], config.get(prefix + 'API_KEY', '')
    mode = 'bearer' if direct else config.get('AGENT_CCR_AUTH_MODE', 'bearer')
    headers = {'x-api-key': key} if mode == 'api_key' else {}
    hooks = {'request': [_remove_bearer]} if mode != 'bearer' else {}
    timeout = httpx.Timeout(read_timeout or positive_setting('AGENT_MODEL_READ_TIMEOUT_SECONDS', 900, float),
                            connect=5, write=60, pool=5)
    transport = httpx.AsyncClient(timeout=timeout, trust_env=False, event_hooks=hooks)
    return AsyncOpenAI(base_url=base, api_key=key if mode == 'bearer' and key else 'unused',
                       default_headers=headers, max_retries=0, http_client=transport, timeout=timeout)


def protect_process_environment():
    # Linux exposes initial environment variables in /proc. Keep commands started by tools from reading them.
    pr_set_dumpable = 4
    if ctypes.CDLL(None, use_errno=True).prctl(pr_set_dumpable, 0, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def model_settings(*, tools=False):
    return ModelSettings(
        max_tokens=positive_setting('AGENT_MAX_OUTPUT_TOKENS', DEFAULT_MODEL_OUTPUT_TOKENS),
        parallel_tool_calls=False if tools else None,
    )


def model_route_priority(value):
    priority = (value or '').strip().lower() or 'direct'
    if priority not in {'ccr', 'direct'}:
        raise RuntimeError('CHAT_MODEL_ROUTE_PRIORITY 只能设置为 direct 或 ccr')
    return priority


class RoutedChatModel(Model):
    def __init__(self, candidates, on_fallback, on_attempt_failure):
        self._standby = deque(candidates)
        if not self._standby:
            raise RuntimeError('未配置可用的模型调用链路')
        self.route, self._active_model = self._standby.popleft()
        self._on_fallback = on_fallback
        self._on_attempt_failure = on_attempt_failure

    @property
    def active_model_name(self):
        return self._active_model.model

    def _advance_route(self, error):
        if self.route == 'ccr':
            if not gateway_unavailable(error):
                return False
        elif not direct_model_unavailable(error):
            if getattr(error, 'status_code', None) not in {401, 402, 403, 429}:
                return False
            # Direct models share credentials. Only an unused CCR route can help here.
            self._standby = deque(candidate for candidate in self._standby if candidate[0] == 'ccr')
        if not self._standby:
            return False
        self.route, self._active_model = self._standby.popleft()
        if self._on_fallback:
            self._on_fallback(self.route, self.active_model_name, error_detail(error))
        return True

    def _report_attempt_failure(self, error, started):
        if self._on_attempt_failure:
            duration_ms = round((time.monotonic() - started) * 1000)
            self._on_attempt_failure(self.route, self.active_model_name, duration_ms, error_detail(error, message_limit=240))

    async def get_response(self, *args, **kwargs):
        return await self._request(lambda: self._active_model.get_response(*args, **kwargs))

    async def _request(self, send):
        while True:
            started = time.monotonic()
            try:
                return await send()
            except (APIError, httpx.HTTPError) as error:
                self._report_attempt_failure(error, started)
                if not self._advance_route(error):
                    raise

    async def stream_response(self, *args, **kwargs):
        while True:
            started = time.monotonic()
            initial_events = []
            output_started = False
            try:
                async with aclosing(self._active_model.stream_response(*args, **kwargs)) as stream:
                    async for event in stream:
                        if not output_started:
                            if event.type in {'response.created', 'response.in_progress'}:
                                initial_events.append(event)
                                continue
                            output_started = True
                            for initial in initial_events:
                                yield initial
                        yield event
                return
            except (APIError, httpx.HTTPError) as error:
                self._report_attempt_failure(error, started)
                if output_started or not self._advance_route(error):
                    raise


def model_candidates(model, config, *, has_ccr_client=False):
    """宿主机记录的首选模型和沙箱执行顺序共用同一份环境快照。"""
    priority = model_route_priority(config.get('CHAT_MODEL_ROUTE_PRIORITY'))
    names = json.loads(config.get('AGENT_FALLBACK_MODELS') or '[]')
    if not names and (legacy_name := config.get('AGENT_FALLBACK_MODEL')):
        names = [legacy_name]
    direct = [('direct', name) for name in names]
    ccr = [('ccr', model)] if has_ccr_client or config.get('OPENAI_BASE_URL') else []
    return ccr + direct if priority == 'ccr' else direct + ccr


@asynccontextmanager
async def _routed_clients(model, config, primary_client, on_fallback, on_attempt_failure, read_timeout,
                          model_factory=None):
    config = os.environ if config is None else config
    routes = model_candidates(model, config, has_ccr_client=primary_client is not None)
    async with AsyncExitStack() as stack:
        clients = {'ccr': primary_client}
        candidates = []
        for route, name in routes:
            if clients.get(route) is None:
                clients[route] = await stack.enter_async_context(
                    openai_client(config, direct=route == 'direct', read_timeout=read_timeout))
            factory = model_factory or OpenAIChatCompletionsModel
            candidates.append((route, factory(model=name, openai_client=clients[route])))
        yield RoutedChatModel(candidates, on_fallback, on_attempt_failure), clients


@asynccontextmanager
async def model_session(model, *, config=None, primary_client=None, on_fallback=None, on_attempt_failure=None,
                        read_timeout=None, model_factory=None):
    set_tracing_disabled(True)
    async with _routed_clients(model, config, primary_client, on_fallback, on_attempt_failure, read_timeout,
                               model_factory) as (router, _):
        yield router


async def routed_completion(config, *, read_timeout, on_attempt_failure=None, **params):
    """单次结构化请求复用沙箱路由，保留原始 finish_reason，不启动 Agent。"""
    async with _routed_clients(config['OPENAI_MODEL'], config, None, None, on_attempt_failure, read_timeout) as (router, clients):
        def send():
            return clients[router.route].chat.completions.create(model=router.active_model_name, **params)

        response = await router._request(send)
        return response, router.route, router.active_model_name


def error_detail(exc, *, message_limit=800):
    error_type = type(exc).__name__
    if isinstance(exc, (APIConnectionError, *_TRANSPORT_EXCEPTIONS)):
        cause = exc
        while cause is not None:
            cause_type = type(cause).__name__
            if isinstance(cause, _TRANSPORT_EXCEPTIONS) and (reason := _TRANSPORT_ERRORS.get(cause_type)):
                return f'{error_type} ({cause_type})：{reason}'
            if isinstance(cause, ConnectionResetError):
                return f'{error_type} (ConnectionResetError)：连接被重置'
            cause = cause.__cause__
        return f'{error_type}：模型连接失败'
    if isinstance(exc, APIError):
        status = getattr(exc, 'status_code', None)
        request_id = getattr(exc, 'request_id', None)
        body = exc.body
        if isinstance(body, dict) and isinstance(body.get('error'), dict):
            body = body['error']
        error = body if isinstance(body, dict) else {}
        metadata = [f'HTTP {status}'] if status is not None else []
        for key, value in (('code', error.get('code') or exc.code), ('type', error.get('type') or exc.type),
                           ('request_id', request_id or error.get('request_id'))):
            if isinstance(value, (str, int)) and re.fullmatch(r'[\w./:-]{1,128}', str(value)):
                metadata.append(f'{key}={value}')
        label = f'{error_type} ({", ".join(metadata)})' if metadata else error_type
        # The SDK exception text can include the complete body. Keep only the provider's error message.
        message = error.get('message')
        if message is None and isinstance(body, str) and not body.lstrip().startswith(('<', '{', '[')):
            message = body
        if isinstance(message, str) and message.strip():
            label += '：' + safe_error_text(message, limit=message_limit)
        return safe_error_text(label, limit=1200)
    message = str(exc)
    if message.startswith('Invalid JSON input for tool '):
        # Agents SDK may include the full model-generated tool arguments in this exception.
        message = message.split(':', 1)[0]
    return f'{error_type}：{safe_error_text(message, limit=1600)}' if message else error_type


def safe_error_text(message, *, limit=800, secrets=()):
    keys = ('OPENAI_API_KEY', 'AGENT_FALLBACK_API_KEY', 'KNOWLEDGE_RUN_TOKEN',
            'CHAT_CCR_API_KEY', 'CHAT_DIRECT_API_KEY', 'INTRANET_MODEL_API_KEY')
    values = set(secrets)
    values.update(os.environ.get(key) for key in keys)
    for secret in sorted((value for value in values if isinstance(value, str) and value), key=len, reverse=True):
        message = message.replace(secret, '[REDACTED]')
    message = re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._~+/-]+|\bsk-[A-Za-z0-9_-]+', '[REDACTED]', message)
    message = ' '.join(message.split())
    return message if len(message) <= limit else message[:limit - 1] + '…'


def workspace_tools(work_dir, *, trace=None):
    work_dir = Path(work_dir).resolve()
    writable = (work_dir, Path('/output'))
    readable = (*writable, Path('/input'))

    def checked(path, roots):
        candidate = (work_dir / path).resolve()
        if not any(candidate.is_relative_to(root) for root in roots):
            raise ValueError('路径不在本次任务的允许目录内')
        return candidate

    def files(directory, pattern):
        # Match from a validated directory and never follow a symlink out of the allowed roots.
        base = checked(directory, readable)
        for entry in base.glob(pattern):
            if not entry.is_symlink() and any(entry.resolve().is_relative_to(root) for root in readable):
                yield entry

    @function_tool(name_override='Read', strict_mode=False)
    def read(path: str, offset: int = 1, limit: int = 200) -> str:
        """读取文本文件或有文本层的 PDF，从第 offset 行开始，最多返回 limit 行。"""
        from itertools import islice
        if offset < 1 or limit < 1:
            raise ValueError('行号和行数必须为正整数')
        source = checked(path, readable)
        start, stop = offset - 1, offset - 1 + min(limit, 500)
        if source.suffix.lower() == '.pdf':
            import pymupdf

            with pymupdf.open(source) as document:
                lines = (line for page in document for line in page.get_text().splitlines(keepends=True))
                return ''.join(islice(lines, start, stop))[:_TOOL_OUTPUT_LIMIT]
        with source.open(encoding='utf-8') as stream:
            return ''.join(line[:_TOOL_OUTPUT_LIMIT] for line in islice(stream, start, stop))[:_TOOL_OUTPUT_LIMIT]

    @function_tool(name_override='Glob', strict_mode=False)
    def glob(pattern: str, directory: str = '.') -> str:
        """在目录内按 glob 模式查找文件，例如 **/*.xlsx。"""
        from itertools import islice
        return '\n'.join(str(entry) for entry in islice(files(directory, pattern), 200))

    @function_tool(name_override='Grep', strict_mode=False)
    def grep(text: str, directory: str = '.', pattern: str = '**/*') -> str:
        """在匹配的文本文件内搜索字面文本，返回文件名和行号。"""
        matches = []
        for entry in files(directory, pattern):
            if not entry.is_file() or entry.stat().st_size > 1024 * 1024:
                continue
            try:
                lines = entry.read_text(encoding='utf-8').splitlines()
            except UnicodeError:
                continue
            for number, line in enumerate(lines, 1):
                if text in line:
                    matches.append(f'{entry}:{number}: {line[:500]}')
                    if len(matches) >= 50:
                        return '\n'.join(matches)
        return '\n'.join(matches)

    @function_tool(name_override='Write', strict_mode=False)
    def write(path: str, content: str) -> str:
        """在任务工作目录或 /output 中创建或覆盖 UTF-8 文本文件。"""
        target = checked(path, writable)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
        return f'已写入 {target}'

    @function_tool(name_override='Edit', strict_mode=False)
    def edit(path: str, old_text: str, new_text: str) -> str:
        """将 UTF-8 文件中唯一匹配的 old_text 替换为 new_text。"""
        target = checked(path, writable)
        text = target.read_text(encoding='utf-8')
        if not old_text or text.count(old_text) != 1:
            raise ValueError('要替换的文字必须恰好出现一次')
        target.write_text(text.replace(old_text, new_text, 1), encoding='utf-8')
        return f'已更新 {target}'

    @function_tool(name_override='Bash', strict_mode=False)
    async def bash(ctx: ToolContext, command: str, timeout_seconds: int = 120) -> str:
        """在本任务的 Docker 沙箱内执行文件处理或交付所需的命令。"""
        if not 1 <= timeout_seconds <= 600:
            raise ValueError('命令时限必须在 1 到 600 秒之间')
        if trace:
            trace({'id': ctx.tool_call_id, 'command': command[:16000]})
        env = {name: os.environ[name] for name in (
            'PATH', 'LANG', 'LC_ALL', 'HOME', 'TMPDIR', 'PYTHONUSERBASE',
            'PIP_INDEX_URL', 'PIP_TRUSTED_HOST', 'NPM_CONFIG_REGISTRY',
            'NPM_CONFIG_PREFIX', 'NPM_CONFIG_CACHE',
        ) if name in os.environ}
        process = await asyncio.create_subprocess_exec(
            '/bin/bash', '-c', command, cwd=work_dir, env=env,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True,
        )
        output = bytearray()
        try:
            async with asyncio.timeout(timeout_seconds):
                while data := await process.stdout.read(8192):
                    output.extend(data[:max(0, _TOOL_OUTPUT_LIMIT - len(output))])
                status = await process.wait()
            result = f'退出码 {status}\n' + output.decode('utf-8', errors='replace')
        except TimeoutError:
            status = 124
            result = f'命令超过 {timeout_seconds} 秒，已停止\n' + output.decode('utf-8', errors='replace')
        finally:
            # Also clean up descendants if the shell exits while leaving background jobs.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
        if trace:
            trace({'id': ctx.tool_call_id, 'result': result[:_TOOL_OUTPUT_LIMIT], 'is_error': status != 0})
        return result

    return [read, glob, grep, write, edit, bash]
