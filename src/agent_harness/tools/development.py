import os
import re
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_harness.sandbox.docker import run_command_in_docker
from agent_harness.sandbox.patch import checked_path
from agent_harness.sandbox.workspace import PathViolationError, SandboxWorkspace
from agent_harness.tools.permissions import PermissionLevel
from agent_harness.tools.registry import ToolOutput, ToolRegistry, ToolSpec


class CreateFileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=512)
    content: str = Field(max_length=250_000)


class CommandArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: Literal["python_syntax", "json_validate", "unittest"]
    path: str = Field(min_length=1, max_length=512)


def _target(box: SandboxWorkspace, rel: str) -> Path:
    try:
        return checked_path(box.root, rel)
    except ValueError as exc:
        raise PathViolationError(str(exc)) from exc


def create_exclusive(path: Path, data: bytes) -> None:
    """先完整落盘，再原子创建硬链接，目标已存在时绝不覆盖。"""
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".agent-new-", delete=False) as handle:
        staged = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.link(staged, path)
        finally:
            handle.close()
            staged.unlink(missing_ok=True)


def register_development(registry: ToolRegistry, box: SandboxWorkspace, timeout_sec: float):
    async def create(args: CreateFileArgs) -> ToolOutput:
        target = _target(box, args.path)
        data = args.content.encode("utf8")
        if target.exists() or args.path in box.changes:
            return ToolOutput(ok=False, error_type="edit_error", content="文件已存在，请用 edit_file")
        try:
            create_exclusive(target, data)
        except OSError as exc:
            return ToolOutput(ok=False, error_type="edit_error", content=f"创建失败 {exc}")
        box.changes[args.path] = (None, data)
        return ToolOutput(ok=True, content=f"已新建 {args.path}，共 {len(data)} 字节")

    async def controlled(args: CommandArgs) -> ToolOutput:
        target = _target(box, args.path)
        path = "./" + args.path
        if args.command == "unittest":
            if not target.is_dir():
                return ToolOutput(ok=False, error_type="tool_error", content="unittest 需要测试目录")
            argv = ["python", "-m", "unittest", "discover", "-s", path]
        else:
            if not target.is_file():
                return ToolOutput(ok=False, error_type="tool_error", content="请输入已有文件")
            module = "ast" if args.command == "python_syntax" else "json.tool"
            argv = ["python", "-I", "-B", "-S", "-m", module, path]
        result = await run_command_in_docker(argv, cwd=box.root, image=box.docker_image,
                                             timeout_sec=timeout_sec, max_stream_bytes=8192)
        if result.timed_out:
            return ToolOutput(ok=False, error_type="timeout", content="命令超时，容器已停止")
        if result.exit_code:
            return ToolOutput(ok=False, error_type="command_failed", exit_code=result.exit_code,
                              content=(result.stderr or result.stdout)[-3000:])
        if args.command == "unittest" and re.search(r"(?m)^Ran 0 tests? in ", result.stderr):
            return ToolOutput(ok=False, error_type="no_tests", exit_code=0,
                              content="unittest 没有发现任何测试，请核对目录和测试名称。")
        return ToolOutput(ok=True, exit_code=0, content=result.stderr[-1600:] or "检查通过")

    registry.register(ToolSpec(name="create_file", description="在沙盒中新建 UTF-8 文件，可创建父目录，不能覆盖。",
                               args_model=CreateFileArgs, permission_level=PermissionLevel.WORKSPACE_WRITE,
                               handler=create))
    if box.mode == "docker":
        registry.register(ToolSpec(name="run_command",
                                   description="只可在隔离容器中检查 Python 语法、JSON 格式，或对指定目录执行 unittest。",
                                   args_model=CommandArgs, permission_level=PermissionLevel.HIGH_RISK,
                                   handler=controlled))
