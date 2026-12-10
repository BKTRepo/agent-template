"""OpenAI Agents SDK runtime staged into the existing per-task Docker sandbox."""
import asyncio
import ctypes
import math
import os
import signal
from pathlib import Path

import httpx
from agents import ModelSettings, OpenAIChatCompletionsModel, function_tool, set_tracing_disabled
from agents.tool_context import ToolContext
from openai import AsyncOpenAI, APIError

_TOOL_OUTPUT_LIMIT = 32000


def positive_setting(name, default, parse=int):
    value = os.environ.get(name, '').strip()
    try:
        result = parse(value) if value else default
        if not math.isfinite(result) or result <= 0:
            raise ValueError
    except (ValueError, OverflowError):
        raise RuntimeError(f'{name} 必须是正数') from None
    return result


def openai_client():
    base = os.environ.get('OPENAI_BASE_URL', '').strip()
    key = os.environ.get('OPENAI_API_KEY', '').strip()
    if not base or not key:
        raise RuntimeError('缺少 New API 网关地址或访问密钥')
    set_tracing_disabled(True)
    timeout = httpx.Timeout(positive_setting('AGENT_MODEL_READ_TIMEOUT_SECONDS', 900, float),
                            connect=10, write=60, pool=10)
    return AsyncOpenAI(base_url=base, api_key=key, max_retries=0,
                       http_client=httpx.AsyncClient(timeout=timeout, trust_env=False))


def protect_process_environment():
    # Linux exposes initial environment variables in /proc. Keep commands started by tools from reading them.
    pr_set_dumpable = 4
    if ctypes.CDLL(None, use_errno=True).prctl(pr_set_dumpable, 0, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def model_settings(*, tools=False):
    return ModelSettings(
        max_tokens=positive_setting('AGENT_MAX_OUTPUT_TOKENS', 32000),
        parallel_tool_calls=False if tools else None,
    )


def chat_model(model, client):
    return OpenAIChatCompletionsModel(model=model, openai_client=client)


def error_detail(exc):
    if isinstance(exc, APIError):
        status = getattr(exc, 'status_code', None)
        request_id = getattr(exc, 'request_id', None)
        if status is None:
            return type(exc).__name__
        suffix = f', request_id={request_id}' if request_id else ''
        return f'{type(exc).__name__} (HTTP {status}{suffix})'
    return f'{type(exc).__name__}: {exc}'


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
