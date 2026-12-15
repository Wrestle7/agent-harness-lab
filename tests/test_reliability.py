import asyncio
import json
import os
from pathlib import Path
import subprocess

import pytest

from agent_harness.context import ContextManager, ContextPolicy
from agent_harness.loop.engine import _pytest_failure_signature
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.sandbox.patch import export_patch
from agent_harness.schemas import ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.tools.builtin import _atomic_write

BASE = Path(__file__).resolve().parents[1] / "benchmarks" / "task_02_ini_parser"
PARSER = "src/parser.py"


def tool(name, **args):
    return ToolCall(id=name, name=name, arguments_raw=json.dumps(args))


async def test_pytest_node_and_failure_identity():
    with SandboxWorkspace(BASE) as box:
        registry = create_builtin_registry(box)
        policy = AutoApprovePolicy()
        target = "tests/test_parser.py::test_basic_sections_and_comments"
        passed = await registry.execute(tool("run_pytest", target=target), permission_policy=policy)
        # 父项目启用了 -q，叠加工具自带的 -q 后 pytest 会省略摘要。
        assert passed.ok and passed.exit_code == 0
        assert passed.content.splitlines()[0].split() == [".", "[100%]"]
        failed = "tests/test_parser.py::test_preserves_hash_inside_double_quotes"
        signatures = []
        for timeout in (20, 30):
            call = tool("run_pytest", target=failed, timeout_sec=timeout)
            result = await registry.execute(call, permission_policy=policy)
            assert result.exit_code == 1 and result.error_type == "pytest_failed"
            signatures.append(_pytest_failure_signature(call, result.content))
        assert signatures[0] and signatures[0] == signatures[1]
        assert signatures[0][0] == failed
        assert _pytest_failure_signature(call, passed.content) is None
        missing = await registry.execute(tool("run_pytest", target=target + "_missing"),
                                         permission_policy=policy)
        assert missing.exit_code == 4 and missing.error_type == "pytest_error"


async def test_cancel_and_stale_write_leave_original_intact():
    with SandboxWorkspace(BASE) as box:
        path = box.root / PARSER
        before = path.read_bytes()
        updated = before.replace(b"Lightweight", b"Small")
        assert before != updated
        worker = asyncio.create_task(_atomic_write(path, updated, before))
        await asyncio.sleep(0)
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
        with pytest.raises(OSError, match="文件已变化"):
            await _atomic_write(path, updated, updated)
        assert path.read_bytes() == before
        assert not list(path.parent.glob(".agent-edit-*"))


async def test_patch_preserves_existing_changes_and_excludes_unedited_files(tmp_path):
    with SandboxWorkspace(BASE) as source:
        target = source.root / PARSER
        # 同一文件已有未提交修改，且另一文件也有修改。
        target.write_bytes(target.read_bytes().replace(b"Lightweight", b"Local"))
        other = source.root / "src/errors.py"
        other.write_bytes(other.read_bytes() + b"\n")
        before, untouched = target.read_bytes(), other.read_bytes()
        dest = tmp_path / "fix.patch"
        with SandboxWorkspace(source.root) as box:
            registry = create_builtin_registry(box)
            for old, new in (("line.split", "line.rsplit"), ("line.rsplit", "line.partition")):
                result = await registry.execute(
                    tool("edit_file", path=PARSER, old_text=old, new_text=new),
                    permission_policy=AutoApprovePolicy())
                assert result.ok and "修改后局部片段" in result.content
            expected = (box.root / PARSER).read_bytes()
            assert export_patch(box.changes, dest) == dest
            with pytest.raises(FileExistsError):
                export_patch(box.changes, dest)
        assert target.read_bytes() == before and b"Local" in before
        assert b"errors.py" not in dest.read_bytes() and b"line.rsplit" not in dest.read_bytes()
        with SandboxWorkspace(source.root) as replay:
            subprocess.run(["git", "-c", "core.autocrlf=false", "apply", str(dest)],
                           cwd=replay.root, check=True,
                           env=dict(os.environ, GIT_CEILING_DIRECTORIES=str(replay.root.parent)))
            assert (replay.root / PARSER).read_bytes() == expected
            assert (replay.root / "src/errors.py").read_bytes() == untouched


async def test_rejected_edit_keeps_latest_successful_read():
    with SandboxWorkspace(BASE) as box:
        registry = create_builtin_registry(box)
        messages = []
        failed = set()
        for call in (tool("read_file", path=PARSER),
                     tool("edit_file", path=PARSER, old_text="return", new_text="yield")):
            response = await registry.execute(call, permission_policy=AutoApprovePolicy())
            if not response.ok:
                failed.add(call.id)
            messages.extend([
                {"role": "assistant", "tool_calls": [{"id": call.id, "function": {
                    "name": call.name, "arguments": call.arguments_raw}}]},
                {"role": "tool", "tool_call_id": call.id, "content": response.content},
            ])
        assert failed == {"edit_file"} and response.error_type == "edit_error"
        manager = ContextManager(ContextPolicy(keep_recent_tool_messages=0, protect_unique_read_files=1))
        view = manager.prepare_messages_for_llm(messages, failed_calls=failed)
        assert "_strip_inline_comment" in view.messages[1]["content"]
        assert not box.changes


async def test_no_op_edit_is_not_a_successful_write():
    with SandboxWorkspace(BASE) as box:
        result = await create_builtin_registry(box).execute(
            tool("edit_file", path=PARSER, old_text="line.split", new_text="line.split"),
            permission_policy=AutoApprovePolicy())
        assert result.error_type == "edit_error" and not box.changes


async def test_near_match_only_gives_hint():
    with SandboxWorkspace(BASE) as box:
        path = box.root / PARSER
        before = path.read_bytes()
        result = await create_builtin_registry(box).execute(
            tool("edit_file", path=PARSER, old_text="def _unquote(val: str) -> str:", new_text=""),
            permission_policy=AutoApprovePolicy())
        assert result.error_type == "edit_error" and "def _unquote(value: str)" in result.content
        assert path.read_bytes() == before and not box.changes
