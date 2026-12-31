"""一次性 Docker Skill 沙箱执行器。

该模块只负责创建、限制和清理容器，不关心测试用例生成的业务逻辑。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Mapping
from services.docker_paths import docker_source
from services.sandbox_handoff import SandboxSession, disconnect


class SandboxValidationError(ValueError):
    """沙箱挂载路径或运行参数不符合安全约束。"""


@dataclass(frozen=True)
class SandboxConfig:
    """一次容器运行需要的受控参数。"""

    skill_dir: Path
    input_dir: Path
    output_dir: Path
    command: tuple[str, ...]
    image: str
    environment: Mapping[str, str]
    # None 表示不限制容器业务执行时长；仍保留容器资源隔离和最终清理逻辑。
    timeout_seconds: float | None = None
    memory: str = "1g"
    cpus: float = 1.0
    network: str = "bridge"
    max_output_bytes: int = 200_000
    on_stdout_line: Callable[[str], Awaitable[None]] | None = None
    # 宿主机按已发生的后台重试核算等待时长，不能由模型指定延长秒数。
    retry_wait_seconds: Callable[[], int] | None = None


@dataclass(frozen=True)
class SandboxResult:
    """容器运行的最小可诊断结果。"""

    status: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    container_name: str
    cleanup_succeeded: bool
    error: str | None = None


def _validate_directory(directory: Path, *, label: str, require_skill: bool = False) -> Path:
    """解析目录并禁止其内部软链接越过当前挂载边界。"""
    resolved = directory.expanduser().resolve(strict=True)
    if not resolved.is_dir():
        raise SandboxValidationError(f"{label}不是目录：{resolved}")
    if require_skill and not (resolved / "SKILL.md").is_file():
        raise SandboxValidationError(f"Skill 目录缺少 SKILL.md：{resolved}")
    for item in resolved.rglob("*"):
        if item.is_symlink() and not item.resolve(strict=False).is_relative_to(resolved):
            raise SandboxValidationError(f"{label}中存在指向目录外的软链接：{item}")
    return resolved


def _overlap(left: Path, right: Path) -> bool:
    """判断两个目录是否相同或互为父子目录。"""
    return left == right or left.is_relative_to(right) or right.is_relative_to(left)


async def _read_output(stream, limit, on_line=None):
    """Drain both streams even when diagnostic text has reached the retention cap."""
    data = bytearray()
    while line := await stream.readline():
        if on_line:
            await on_line(line.decode(errors='replace'))
        if len(data) <= limit:
            data.extend(line[:limit + 1 - len(data)])
    return data[:limit].decode(errors='replace') + ('\n[日志已截断]' if len(data) > limit else '')


class DockerSandboxRunner:
    """启动最小权限沙箱并读取可回放的容器日志。"""

    def __init__(self, docker_bin: str = "docker") -> None:
        self.docker_bin = docker_bin

    def _docker(self, *args: str, timeout: float = 15) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.docker_bin, *args], text=True, capture_output=True, check=False, timeout=timeout
        )

    def ensure_available(self) -> None:
        """在真正运行前确认 Docker CLI 与守护进程均可用。"""
        try:
            result = self._docker("info", "--format", "{{.ServerVersion}}", timeout=20)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Docker CLI 或 Docker 守护进程不可用") from exc
        if result.returncode != 0:
            raise RuntimeError(f"Docker 守护进程不可用：{result.stderr.strip()}")

    def command(self, config: SandboxConfig, container_name: str):
        skill_dir = _validate_directory(config.skill_dir, label="Skill 目录", require_skill=True)
        input_dir = _validate_directory(config.input_dir, label="输入目录")
        output_dir = _validate_directory(config.output_dir, label="输出目录")
        if any(_overlap(left, right) for left, right in (
            (skill_dir, input_dir), (skill_dir, output_dir), (input_dir, output_dir)
        )):
            raise SandboxValidationError("Skill、输入和输出目录必须彼此独立")
        if not config.command:
            raise SandboxValidationError("容器执行命令不能为空")
        if config.timeout_seconds is not None and config.timeout_seconds <= 0:
            raise SandboxValidationError("超时时间必须为正数或 None")
        if not config.environment:
            raise SandboxValidationError("模型配置不能为空")
        if any(not key.isidentifier() or not value for key, value in config.environment.items()):
            raise SandboxValidationError("模型环境变量名称或值不合法")

        self.ensure_available()
        args = [
            self.docker_bin, "create", "--name", container_name,
            "--read-only", "--security-opt", "no-new-privileges:true",
            "--cap-drop", "ALL", "--pids-limit", "128",
            "--memory", config.memory, "--cpus", str(config.cpus),
            "--network", config.network, "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "--mount", f"type=bind,src={docker_source(skill_dir)},dst=/skill,readonly",
            "--mount", f"type=bind,src={docker_source(input_dir)},dst=/input,readonly",
            "--mount", f"type=bind,src={docker_source(output_dir)},dst=/output",
            "--workdir", "/skill",
            "--env", "HOME=/tmp",
            "--env", "XDG_CACHE_HOME=/tmp/.cache",
            "--env", "XDG_CONFIG_HOME=/tmp/.config",
            "--env", "XDG_DATA_HOME=/tmp/.local/share",
        ]
        if hasattr(os, "getuid") and hasattr(os, "getgid"):
            args.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
        for name in config.environment:
            args.extend(["--env", name])
        args.extend([config.image, *config.command])

        return args

    async def run(self, config: SandboxConfig, session: SandboxSession) -> SandboxResult:
        """A reconnect follows the original container, even if the image tag has changed."""
        command = None
        if not session.record:
            command = await asyncio.to_thread(self.command, config, session.name)
            session.prepare(timeout=config.timeout_seconds)
        process = await session.follow(command, config.environment)
        output = asyncio.create_task(_read_output(process.stdout, config.max_output_bytes, config.on_stdout_line))
        errors = asyncio.create_task(_read_output(process.stderr, config.max_output_bytes))
        timeout = None if session.finished else session.record['timeout']
        code = error = None
        stdout = stderr = ''
        try:
            pending = {output, errors}
            while pending:
                # Replayed retry events restore the original timeout allowance.
                waited = config.retry_wait_seconds() if config.retry_wait_seconds else 0
                remaining = None if timeout is None else max(0.1, timeout + waited - session.elapsed)
                done, pending = await asyncio.wait(pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
                for reader in done:
                    reader.result()
                if not done and (not config.retry_wait_seconds or config.retry_wait_seconds() <= waited):
                    status = 'timed_out'
                    error = f'执行超过 {timeout:g} 秒'
                    break
            else:
                code = await session.exit_code(process)
                stdout, stderr = output.result(), errors.result()
                status = 'succeeded' if code == 0 else 'failed'
        finally:
            for reader in (output, errors):
                reader.cancel()
            await asyncio.gather(output, errors, return_exceptions=True)
            await disconnect(process)
        # Only the owner may remove the container, after result commit or before a retry.
        return SandboxResult(status, code, stdout, stderr, round(session.elapsed * 1000),
                             session.name, False, error)
