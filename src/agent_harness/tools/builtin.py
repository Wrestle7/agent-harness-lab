"""内置受控工具（list_files / read_file / grep / edit_file / run_pytest）。

全部工具均绑定到单个 SandboxWorkspace 实例，所有路径访问必须经过 sandbox.resolve_path()。
"""

from __future__ import annotations

import asyncio
import difflib
import heapq
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_harness.loop.errors import ProbeOutcome, execute_write_with_state_probe
from agent_harness.sandbox.process import run_subprocess_in_sandbox
from agent_harness.sandbox.patch import checked_path
from agent_harness.sandbox.workspace import DEFAULT_IGNORE_NAMES, PathViolationError, SandboxWorkspace
from agent_harness.tools.permissions import PermissionLevel
from agent_harness.tools.registry import ToolOutput, ToolRegistry, ToolSpec


DEFAULT_MAX_READ_LINES = 200
DEFAULT_MAX_FILE_BYTES = 1_000_000  # 1MB 上限，防止读取巨型文件或二进制块


def _edit_hint(original: str, old_text: str) -> str:
    """仅返回候选行供模型复查，写入仍要求精确唯一匹配。"""
    needle = max((s.strip() for s in old_text.splitlines()), key=len, default="")[:160]
    if len(needle) < 4:
        return ""
    lines = original.splitlines()
    candidates = [s.strip()[:160] for s in lines[:5000]]
    matches = difflib.get_close_matches(needle, candidates, n=1, cutoff=0.72)
    if not matches:
        return ""
    index = candidates.index(matches[0])
    return f"\n相似行仅供核对 L{index+1}: {lines[index][:160]}"


async def _atomic_write(path: Path, data: bytes, before: bytes) -> None:
    # 后台线程只写临时文件。取消后不再执行提交，避免迟到的线程覆盖后续编辑。
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".agent-edit-", delete=False) as temp:
        staged = Path(temp.name)
    try:
        worker = asyncio.create_task(asyncio.to_thread(staged.write_bytes, data))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            # Windows 要先关闭文件句柄再清理临时文件。
            await asyncio.shield(worker)
            raise
        if path.read_bytes() != before:
            raise OSError("保存前文件已变化，请重新读取后编辑")
        shutil.copymode(path, staged)
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


class ReadFileArgs(BaseModel):
    """读取沙盒内文本文件（支持按行号范围分页读取）。"""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, description="沙盒内文件相对路径")
    start_line: int = Field(default=1, ge=1, description="起始行号（从 1 开始，包含）")
    end_line: int | None = Field(
        default=None,
        ge=1,
        description="结束行号（包含）；省略时默认从 start_line 起最多读取 200 行",
    )

    @model_validator(mode="after")
    def _check_line_range(self) -> ReadFileArgs:
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line 不能小于 start_line")
        return self


class GrepArgs(BaseModel):
    """在沙盒内递归搜索文本或正则表达式匹配行。"""

    model_config = ConfigDict(extra="forbid")

    pattern: str = Field(min_length=1, description="搜索关键字或正则表达式")
    path: str = Field(default=".", description="搜索起始目录或文件（沙盒内相对路径）")
    is_regex: bool = Field(default=False, description="为 True 时按正则表达式匹配，否则按纯文本匹配")
    max_results: int = Field(default=50, ge=1, le=200, description="最多返回的匹配行数")


class ListFilesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = "."
    max_depth: int = Field(default=3, ge=1, le=8)
    max_entries: int = Field(default=200, ge=1, le=500)


class EditFileArgs(BaseModel):
    """通过唯一片段替换精确修改沙盒内文件。"""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, description="要修改的文件路径（沙盒内相对路径）")
    old_text: str = Field(
        min_length=1,
        description="原文件中待替换的精确代码片段（必须在文件中恰好出现 1 次）",
    )
    new_text: str = Field(description="替换后的新代码片段")

    @model_validator(mode="after")
    def normalize_crlf(self) -> EditFileArgs:
        self.old_text = self.old_text.replace("\r\n", "\n")
        self.new_text = self.new_text.replace("\r\n", "\n")
        return self


class RunPytestArgs(BaseModel):
    """在沙盒目录内运行 pytest 验证代码改动。"""

    model_config = ConfigDict(extra="forbid")

    target: str = Field(default=".", description="测试目录、文件或文件::类::测试名（沙盒内相对路径）")
    keyword: str | None = Field(default=None, description="可选 pytest -k 过滤表达式")
    timeout_sec: float | None = Field(
        default=None,
        gt=0.0,
        le=300.0,
        description="单次超时秒数，仅可缩短全局上限",
    )

    @model_validator(mode="after")
    def _check_cli_safety(self) -> RunPytestArgs:
        if self.target.strip().startswith("-"):
            raise ValueError("target 必须是沙盒内路径，不能以 `-` 开头注入命令行参数")
        if self.keyword is not None:
            stripped = self.keyword.strip()
            if not stripped:
                raise ValueError("keyword 不能为空白字符串")
            if stripped.startswith("-"):
                raise ValueError("keyword 不能以 `-` 开头注入 pytest 选项")
        return self


def _is_binary_file(file_path: Path) -> bool:
    """读取前 8KB 判断是否含空字节，避免把二进制文件当文本读出乱码。"""
    with file_path.open("rb") as f:
        sample = f.read(8192)
    return b"\x00" in sample


def create_builtin_registry(
    sandbox: SandboxWorkspace,
    *,
    default_timeout_sec: float = 30.0,
    write_timeout_sec: float = 10.0,
    max_read_lines: int = DEFAULT_MAX_READ_LINES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    write_bytes_fn: Callable[[Path, bytes], Awaitable[None]] | None = None,
    edit_feedback: str = "preview",
) -> ToolRegistry:
    """创建绑定到指定沙盒实例的内置工具。"""
    registry = ToolRegistry(sandbox)

    async def handle_list_files(args: ListFilesArgs) -> ToolOutput:
        base = sandbox.resolve_path(args.path, must_exist=True)
        relative = base.relative_to(sandbox.root)
        if DEFAULT_IGNORE_NAMES.intersection(relative.parts):
            return ToolOutput(ok=False, error_type="tool_error", content="该路径不在文件列表中。")
        if not base.is_dir():
            return ToolOutput(ok=True, content=relative.as_posix())

        pending: list[tuple[str, int, Path]] = []

        def add_children(directory: Path, depth: int) -> None:
            for child in directory.iterdir():
                if child.name not in DEFAULT_IGNORE_NAMES:
                    heapq.heappush(pending, (child.relative_to(sandbox.root).as_posix(), depth, child))

        add_children(base, 1)
        entries: list[str] = []
        while pending:
            path, depth, child = heapq.heappop(pending)
            try:
                resolved = sandbox.resolve_path(child, must_exist=True)
            except (PathViolationError, FileNotFoundError):
                continue
            if DEFAULT_IGNORE_NAMES.intersection(resolved.relative_to(sandbox.root).parts):
                continue
            if len(entries) == args.max_entries:
                entries.append(f"...[已达到 max_entries={args.max_entries} 上限，可缩小 path 或 max_depth]...")
                break
            entries.append(path)
            if depth < args.max_depth and resolved == child and resolved.is_dir():
                add_children(resolved, depth + 1)
        return ToolOutput(ok=True, content="\n".join(entries) or "目录为空。")

    async def handle_read_file(args: ReadFileArgs) -> ToolOutput:
        resolved = sandbox.resolve_path(args.path, must_exist=True)
        if resolved.is_dir():
            return ToolOutput(
                ok=False,
                error_type="tool_error",
                content=f"`{args.path}` 是目录而不是文件，无法读取。",
            )
        if resolved.stat().st_size > max_file_bytes:
            return ToolOutput(
                ok=False,
                error_type="tool_error",
                content=f"文件过大（>{max_file_bytes} 字节），请检查路径或避免直接读取大文件。",
            )
        if _is_binary_file(resolved):
            return ToolOutput(
                ok=False,
                error_type="tool_error",
                content=f"`{args.path}` 是二进制文件，不支持文本读取。",
            )

        text = resolved.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        total_lines = len(lines)
        if total_lines == 0:
            return ToolOutput(ok=True, content=f"[文件 {sandbox.to_relative_posix(resolved)} 为空，共 0 行]")

        start_idx = args.start_line - 1
        if start_idx >= total_lines:
            return ToolOutput(
                ok=False,
                error_type="tool_error",
                content=f"start_line={args.start_line} 超出文件总行数（共 {total_lines} 行）。",
            )

        requested_end = args.end_line if args.end_line is not None else (args.start_line + max_read_lines - 1)
        effective_end = min(requested_end, start_idx + max_read_lines, total_lines)

        numbered = [
            f"L{line_no}: {lines[line_no - 1]}"
            for line_no in range(args.start_line, effective_end + 1)
        ]
        header = (
            f"# {sandbox.to_relative_posix(resolved)} "
            f"(显示第 {args.start_line}-{effective_end} 行 / 共 {total_lines} 行)"
        )
        footer = ""
        if effective_end < total_lines and (args.end_line is None or effective_end < args.end_line):
            footer = f"\n...[已按单次上限截断，可传 start_line={effective_end + 1} 继续读取]..."
        return ToolOutput(ok=True, content=header + "\n" + "\n".join(numbered) + footer)

    async def handle_grep(args: GrepArgs) -> ToolOutput:
        base = sandbox.resolve_path(args.path, must_exist=True)
        regex: re.Pattern[str] | None = None
        if args.is_regex:
            try:
                regex = re.compile(args.pattern)
            except re.error as exc:
                return ToolOutput(
                    ok=False,
                    error_type="validation_error",
                    content=f"正则表达式非法: {exc}。请修正 pattern 或设 is_regex=false。",
                )

        matches: list[str] = []
        truncated = False

        def _search_file(file_path: Path) -> None:
            nonlocal truncated
            try:
                if file_path.stat().st_size > max_file_bytes or _is_binary_file(file_path):
                    return
                content = file_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return

            rel = sandbox.to_relative_posix(file_path)
            for idx, line in enumerate(content.splitlines(), start=1):
                hit = bool(regex.search(line)) if regex is not None else (args.pattern in line)
                if hit:
                    matches.append(f"{rel}:{idx}: {line.strip()}")
                    if len(matches) >= args.max_results:
                        truncated = True
                        return

        if base.is_file():
            _search_file(base)
        else:
            for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if d not in DEFAULT_IGNORE_NAMES)
                for fname in sorted(filenames):
                    candidate = Path(dirpath) / fname
                    # 跳过任何指向沙盒外部的符号链接文件
                    try:
                        resolved_file = sandbox.resolve_path(candidate)
                    except Exception:  # noqa: BLE001
                        continue
                    _search_file(resolved_file)
                    if truncated:
                        break
                if truncated:
                    break

        if not matches:
            return ToolOutput(ok=True, content=f"未在 `{args.path}` 中找到 `{args.pattern}` 的匹配项。")

        summary = "\n".join(matches)
        if truncated:
            summary += f"\n...[已达到 max_results={args.max_results} 上限，可缩小 path 或细化 pattern]..."
        return ToolOutput(ok=True, content=summary)

    async def handle_edit_file(args: EditFileArgs) -> ToolOutput:
        resolved = sandbox.resolve_path(args.path, must_exist=True)
        rel = sandbox.to_relative_posix(resolved)
        try:
            checked_path(sandbox.root, rel)
        except ValueError as exc:
            raise PathViolationError(str(exc)) from exc
        if resolved.is_dir():
            return ToolOutput(
                ok=False,
                error_type="tool_error",
                content=f"`{args.path}` 是目录，不能使用 edit_file 修改。",
            )
        if resolved.stat().st_size > max_file_bytes:
            return ToolOutput(
                ok=False,
                error_type="tool_error",
                content=f"文件过大（>{max_file_bytes} 字节），禁止直接整文件加载替换。",
            )
        if _is_binary_file(resolved):
            return ToolOutput(
                ok=False,
                error_type="tool_error",
                content=f"`{args.path}` 是二进制文件，禁止文本替换。",
            )

        raw_bytes = resolved.read_bytes()
        if rel in sandbox.changes and sandbox.changes[rel][1] != raw_bytes:
            return ToolOutput(ok=False, error_type="edit_error", content="文件已在编辑工具之外变化，拒绝覆盖。")
        source = raw_bytes.decode("utf-8")
        original = source.replace("\r\n", "\n")
        occurrences = original.count(args.old_text)
        if occurrences == 0:
            return ToolOutput(
                ok=False,
                error_type="edit_error",
                content=(
                    f"在 `{args.path}` 中未找到匹配的 old_text。"
                    "请先调用 read_file 查看最新内容，确保缩进和换行完全一致。"
                    f"{_edit_hint(original, args.old_text)}"
                ),
            )
        if occurrences > 1:
            return ToolOutput(
                ok=False,
                error_type="edit_error",
                content=(
                    f"old_text 在 `{args.path}` 中匹配到 {occurrences} 处，无法唯一替换。"
                    "请多补充前后 2-3 行上下文以确保只匹配 1 处。"
                ),
            )

        updated = original.replace(args.old_text, args.new_text, 1)
        if updated == original:
            return ToolOutput(ok=False, error_type="edit_error", content="替换前后内容相同，未修改文件。")
        # 匹配使用 LF 视图。只在替换范围内写入本地换行符，原文件其他段落保持逐字节一致。
        first = original.index(args.old_text)
        if source == original:
            target_bytes = updated.encode("utf-8")
        else:
            # 把 LF 偏移映射到原文，兼容同一文件混用 CRLF 与 LF。
            def raw_offset(pos: int) -> int:
                start = 0
                for _ in range(original.count("\n", 0, pos)):
                    start = source.index("\n", start) + 1
                return start + pos - (original.rfind("\n", 0, pos) + 1)

            left = raw_offset(first)
            right = raw_offset(first + len(args.old_text))
            eol = source.find("\n", left)
            if eol < 0:
                eol = source.rfind("\n")
            newline = "\r\n" if eol > 0 and source[eol - 1] == "\r" else "\n"
            new = args.new_text.replace("\n", newline)
            target_bytes = (source[:left] + new + source[right:]).encode("utf-8")

        def _probe_edit_state() -> ProbeOutcome:
            try:
                cur_bytes = resolved.read_bytes()
            except OSError:
                return "uncertain"
            if cur_bytes == target_bytes:
                return "applied"
            if cur_bytes == raw_bytes:
                return "not_applied"
            return "uncertain"

        probe = await execute_write_with_state_probe(
            lambda: (write_bytes_fn(resolved, target_bytes) if write_bytes_fn
                     else _atomic_write(resolved, target_bytes, raw_bytes)),
            _probe_edit_state,
            timeout_sec=write_timeout_sec,
        )
        if not probe.succeeded:
            return ToolOutput(
                ok=False,
                error_type="write_timeout",
                content=f"修改 `{sandbox.to_relative_posix(resolved)}` 失败：{probe.message}",
            )

        initial = sandbox.changes.get(rel, (raw_bytes, raw_bytes))[0]
        sandbox.changes[rel] = (initial, target_bytes)
        old_lines = len(args.old_text.splitlines())
        new_lines = len(args.new_text.splitlines())
        extra_note = f"（{probe.message}）" if probe.timed_out else ""
        lines = updated.splitlines()
        start = original.count("\n", 0, first)
        preview = "\n".join(
            f"L{i+1}: {lines[i][:160]}" for i in range(max(0, start-1), min(len(lines), start+4))
        )
        feedback = f"\n修改后局部片段：\n{preview}"
        if edit_feedback == "minimal":
            feedback = ""
        elif edit_feedback == "snapshot" and len(updated) <= 4200 and len(lines) <= 180:
            feedback = "\n修改后文件快照：\n" + "\n".join(
                f"L{i}: {line}" for i, line in enumerate(lines, 1)
            )
        return ToolOutput(
            ok=True,
            content=(
                f"已成功修改 `{sandbox.to_relative_posix(resolved)}` "
                f"（替换 1 处：{old_lines} 行 -> {new_lines} 行）。{extra_note}"
                f"{feedback}"
            ),
        )

    async def handle_run_pytest(args: RunPytestArgs) -> ToolOutput:
        path, sep, node = args.target.partition("::")
        resolved_target = sandbox.resolve_path(path, must_exist=True)
        rel_target = sandbox.to_relative_posix(resolved_target)
        if rel_target.startswith(("-", "@")):
            raise ValueError("目标不能解析成命令行参数")
        if sep:
            if not resolved_target.is_file() or not node.strip() or "\x00" in node:
                raise ValueError("无效的 pytest 节点，请使用文件::测试名")
            rel_target += sep + node
        effective_timeout = min(args.timeout_sec or default_timeout_sec, default_timeout_sec)

        pytest_args = ["-q"] if rel_target == "." else ["-q", rel_target]
        if args.keyword:
            pytest_args.extend(["-k", args.keyword.strip()])

        cmd_result = await sandbox.run_pytest(
            pytest_args,
            timeout_sec=effective_timeout,
        )

        combined_output = "\n".join(
            part for part in (cmd_result.stdout.strip(), cmd_result.stderr.strip()) if part
        )

        if cmd_result.timed_out:
            kill_desc = (
                "已强杀 Docker 容器" if sandbox.mode == "docker" else "已强杀整棵进程树"
            )
            return ToolOutput(
                ok=False,
                error_type="timeout",
                exit_code=None,
                content=(
                    f"pytest 执行超时（>{effective_timeout}s），{kill_desc}"
                    f"（killed_process_tree={cmd_result.killed_process_tree}）。\n"
                    f"超时前捕获输出：\n{combined_output or '(无输出)'}"
                ),
            )

        if cmd_result.exit_code == 0:
            return ToolOutput(
                ok=True,
                exit_code=0,
                content=combined_output or "pytest 执行通过（exit_code=0）。",
            )

        return ToolOutput(
            ok=False,
            error_type="pytest_failed" if cmd_result.exit_code == 1 else "pytest_error",
            exit_code=cmd_result.exit_code,
            content=(
                f"pytest 未通过（exit_code={cmd_result.exit_code}）：\n"
                f"{combined_output or '(无输出)'}"
            ),
        )

    registry.register(
        ToolSpec(
            name="list_files",
            description="按字典序列出沙盒内的仓库相对路径，支持限制遍历深度和返回条数。",
            args_model=ListFilesArgs,
            permission_level=PermissionLevel.READ_ONLY,
            handler=handle_list_files,
        )
    )
    registry.register(
        ToolSpec(
            name="read_file",
            description="读取沙盒内指定文件的文本内容（按行号分页，带行号前缀）。",
            args_model=ReadFileArgs,
            permission_level=PermissionLevel.READ_ONLY,
            handler=handle_read_file,
        )
    )
    registry.register(
        ToolSpec(
            name="grep",
            description="在沙盒内按关键字或正则递归搜索代码，返回 文件:行号:内容。",
            args_model=GrepArgs,
            permission_level=PermissionLevel.READ_ONLY,
            handler=handle_grep,
        )
    )
    registry.register(
        ToolSpec(
            name="edit_file",
            description="在沙盒内对指定文件做唯一代码片段替换（old_text 必须恰好匹配 1 次）。",
            args_model=EditFileArgs,
            permission_level=PermissionLevel.WORKSPACE_WRITE,
            handler=handle_edit_file,
        )
    )
    registry.register(
        ToolSpec(
            name="run_pytest",
            description="在沙盒目录内运行 pytest 验证代码修复（受超时与进程树强杀保护）。",
            args_model=RunPytestArgs,
            permission_level=PermissionLevel.HIGH_RISK,
            handler=handle_run_pytest,
        )
    )
    return registry
