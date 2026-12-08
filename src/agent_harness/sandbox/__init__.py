"""隔离沙盒模块导出（支持 local 本地临时目录与 docker 容器双后端）。"""

from agent_harness.sandbox.docker import (
    DEFAULT_DOCKER_IMAGE,
    DockerAvailability,
    DockerSandboxLimits,
    build_docker_run_command,
    check_docker_available,
    force_remove_container,
    run_command_in_docker,
)
from agent_harness.sandbox.process import (
    CommandResult,
    kill_process_tree,
    run_subprocess_in_sandbox,
)
from agent_harness.sandbox.workspace import (
    DEFAULT_IGNORE_NAMES,
    PathViolationError,
    SandboxInitError,
    SandboxWorkspace,
)

__all__ = [
    "CommandResult",
    "DEFAULT_DOCKER_IMAGE",
    "DEFAULT_IGNORE_NAMES",
    "DockerAvailability",
    "DockerSandboxLimits",
    "PathViolationError",
    "SandboxInitError",
    "SandboxWorkspace",
    "build_docker_run_command",
    "check_docker_available",
    "force_remove_container",
    "kill_process_tree",
    "run_command_in_docker",
    "run_subprocess_in_sandbox",
]
