"""隔离沙盒、路径白名单、进程树强杀、4 个 Pydantic 工具与三级权限单测。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

from agent_harness.sandbox import (
    PathViolationError,
    SandboxInitError,
    SandboxWorkspace,
)
from agent_harness.schemas import ToolCall
from agent_harness.tools import (
    AutoApprovePolicy,
    DenyHighRiskPolicy,
    InteractivePermissionPolicy,
    PermissionLevel,
    ToolOutput,
    ToolSpec,
    create_builtin_registry,
)
from agent_harness.trace import JsonlTraceWriter, read_trace


def _make_sample_repo(base: Path) -> Path:
    """创建一个包含源码与测试的最小样本仓库。"""
    repo = base / "sample_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a - b  # intentional bug\n"
        "\n"
        "def dup_line() -> int:\n"
        "    x = 1\n"
        "    x = 1\n"
        "    return x\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    return repo


def _is_pid_alive(pid: int) -> bool:
    """检查指定 PID 当前是否仍存活（支持 Windows 与 POSIX）。"""
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_sandbox_isolates_repo_and_cleans_up(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    sandbox = SandboxWorkspace(repo)
    sandbox_root = sandbox.setup()

    assert sandbox_root.exists()
    assert sandbox_root != repo.resolve()
    assert not (sandbox_root / ".git").exists()  # 应忽略 .git

    # 修改沙盒内文件不能污染源仓库
    sandbox_calc = sandbox_root / "src" / "calc.py"
    sandbox_calc.write_text("# modified in sandbox\n", encoding="utf-8")
    assert "intentional bug" in (repo / "src" / "calc.py").read_text(encoding="utf-8")

    sandbox.cleanup()
    assert not sandbox_root.exists()


def test_sandbox_missing_source_raises_init_error(tmp_path: Path) -> None:
    with pytest.raises(SandboxInitError):
        SandboxWorkspace(tmp_path / "does_not_exist").setup()


def test_sandbox_blocks_path_traversal_and_external_paths(tmp_path: Path) -> None:
    secret_file = tmp_path / ".env"
    secret_file.write_text("SECRET=top_secret\n", encoding="utf-8")
    repo = _make_sample_repo(tmp_path)

    with SandboxWorkspace(repo) as sandbox:
        # 正常相对路径应解析成功
        ok_path = sandbox.resolve_path("src/calc.py", must_exist=True)
        assert ok_path == (sandbox.root / "src" / "calc.py").resolve()

        # ../ 穿越、绝对外部路径、空字节均应拦截
        for bad in (
            "../.env",
            "src/../../.env",
            str(secret_file.resolve()),
            "src/calc.py\x00.txt",
            "   ",
        ):
            with pytest.raises(PathViolationError):
                sandbox.resolve_path(bad)


@pytest.mark.asyncio
async def test_list_files_orders_limits_and_hides_excluded_paths(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    (repo / "hidden_tests").mkdir()
    (repo / "hidden_tests" / "test_holdout.py").write_text("assert True\n", encoding="utf-8")
    with SandboxWorkspace(repo) as sandbox:
        assert not (sandbox.root / "hidden_tests").exists()
        (sandbox.root / "src.py").touch()
        (sandbox.root / "src" / "__pycache__").mkdir()
        registry = create_builtin_registry(sandbox)

        async def list_files(**arguments: object):
            return await registry.execute(
                ToolCall(id="list", name="list_files", arguments_raw=json.dumps(arguments)),
                permission_policy=AutoApprovePolicy(),
            )

        result = await list_files()
        paths = result.content.splitlines()
        assert result.ok
        assert paths == sorted(paths)
        assert {"src", "src.py", "src/calc.py"}.issubset(paths)
        assert not any("hidden_tests" in path or "__pycache__" in path for path in paths)
        shallow = await list_files(max_depth=1, max_entries=2)
        assert len(shallow.content.splitlines()) == 3
        assert "max_entries=2" in shallow.content
        assert not (await list_files(path="../")).ok
        assert not (await list_files(path="hidden_tests")).ok


def test_tools_openai_schema_and_validation_self_healing(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    trace = JsonlTraceWriter(tmp_path / "traces", "run-val-001")

    async def _run() -> None:
        with SandboxWorkspace(repo) as sandbox:
            registry = create_builtin_registry(sandbox)
            policy = AutoApprovePolicy()

            # 1. 导出全部内置工具的 OpenAI Schema。
            schemas = registry.to_openai_tools()
            names = [item["function"]["name"] for item in schemas]
            assert names == ["list_files", "read_file", "grep", "edit_file", "run_pytest"]

            # 2. 非法 JSON 字符串 -> validation_error（不抛异常）
            r_json = await registry.execute(
                ToolCall(id="c1", name="read_file", arguments_raw="{bad json"),
                permission_policy=policy,
                trace=trace,
                step=1,
            )
            assert r_json.ok is False
            assert r_json.error_type == "validation_error"
            assert "JSON" in r_json.content

            # 3. 字段写错（file_path 代替 path）-> validation_error 且提示具体字段
            r_field = await registry.execute(
                ToolCall(
                    id="c2",
                    name="read_file",
                    arguments_raw=json.dumps({"file_path": "src/calc.py"}),
                ),
                permission_policy=policy,
                trace=trace,
                step=2,
            )
            assert r_field.ok is False
            assert r_field.error_type == "validation_error"
            assert "path" in r_field.content
            assert "file_path" in r_field.content

            # 4. 逻辑校验失败（end_line < start_line）-> validation_error
            r_range = await registry.execute(
                ToolCall(
                    id="c3",
                    name="read_file",
                    arguments_raw=json.dumps({"path": "src/calc.py", "start_line": 5, "end_line": 2}),
                ),
                permission_policy=policy,
                trace=trace,
                step=3,
            )
            assert r_range.ok is False
            assert r_range.error_type == "validation_error"

            # 5. 未知工具 -> unknown_tool
            r_unknown = await registry.execute(
                ToolCall(id="c4", name="bash", arguments_raw="{}"),
                permission_policy=policy,
                trace=trace,
                step=4,
            )
            assert r_unknown.ok is False
            assert r_unknown.error_type == "unknown_tool"

    asyncio.run(_run())
    events = read_trace(trace.path)
    assert len(events) == 4
    assert all(e.event_type == "tool_result" for e in events)


def test_builtin_tools_end_to_end_fix_and_pytest(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)

    async def _run() -> None:
        with SandboxWorkspace(repo) as sandbox:
            registry = create_builtin_registry(sandbox)
            policy = AutoApprovePolicy()

            # 1. grep 定位 bug
            r_grep = await registry.execute(
                ToolCall(
                    id="g1",
                    name="grep",
                    arguments_raw=json.dumps({"pattern": "intentional bug"}),
                ),
                permission_policy=policy,
            )
            assert r_grep.ok is True
            assert "src/calc.py:2:" in r_grep.content

            # 2. 非法正则 -> validation_error
            r_bad_re = await registry.execute(
                ToolCall(
                    id="g2",
                    name="grep",
                    arguments_raw=json.dumps({"pattern": "[unclosed", "is_regex": True}),
                ),
                permission_policy=policy,
            )
            assert r_bad_re.ok is False
            assert r_bad_re.error_type == "validation_error"

            # 3. read_file 带行号读取 + 路径穿越拦截
            r_read = await registry.execute(
                ToolCall(
                    id="r1",
                    name="read_file",
                    arguments_raw=json.dumps({"path": "src/calc.py", "start_line": 1, "end_line": 3}),
                ),
                permission_policy=policy,
            )
            assert r_read.ok is True
            assert "L2:     return a - b" in r_read.content

            r_escape = await registry.execute(
                ToolCall(
                    id="r2",
                    name="read_file",
                    arguments_raw=json.dumps({"path": "../../.env"}),
                ),
                permission_policy=policy,
            )
            assert r_escape.ok is False
            assert r_escape.error_type == "path_violation"

            # 4. edit_file：多处匹配报错、0 处匹配报错、唯一匹配成功
            r_dup = await registry.execute(
                ToolCall(
                    id="e1",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {"path": "src/calc.py", "old_text": "    x = 1", "new_text": "    x = 2"}
                    ),
                ),
                permission_policy=policy,
            )
            assert r_dup.ok is False
            assert r_dup.error_type == "edit_error"
            assert "2 处" in r_dup.content

            r_miss = await registry.execute(
                ToolCall(
                    id="e2",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {"path": "src/calc.py", "old_text": "nonexistent_line", "new_text": "x"}
                    ),
                ),
                permission_policy=policy,
            )
            assert r_miss.ok is False
            assert r_miss.error_type == "edit_error"

            # 修复前跑 pytest 应失败
            r_fail = await registry.execute(
                ToolCall(id="p1", name="run_pytest", arguments_raw=json.dumps({})),
                permission_policy=policy,
            )
            assert r_fail.ok is False
            assert r_fail.error_type == "pytest_failed"
            assert r_fail.exit_code == 1

            # 唯一匹配修复 Bug
            r_fix = await registry.execute(
                ToolCall(
                    id="e3",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {
                            "path": "src/calc.py",
                            "old_text": "    return a - b  # intentional bug",
                            "new_text": "    return a + b",
                        }
                    ),
                ),
                permission_policy=policy,
            )
            assert r_fix.ok is True

            # 修复后跑 pytest 应通过
            r_pass = await registry.execute(
                ToolCall(id="p2", name="run_pytest", arguments_raw=json.dumps({})),
                permission_policy=policy,
            )
            assert r_pass.ok is True
            assert r_pass.exit_code == 0

            # target 或 keyword 试图注入命令行参数（以 - 开头）应被拦截
            r_flag = await registry.execute(
                ToolCall(
                    id="p3",
                    name="run_pytest",
                    arguments_raw=json.dumps({"target": "--version"}),
                ),
                permission_policy=policy,
            )
            assert r_flag.ok is False
            assert r_flag.error_type == "validation_error"

            r_kw_flag = await registry.execute(
                ToolCall(
                    id="p4",
                    name="run_pytest",
                    arguments_raw=json.dumps({"keyword": "--override-ini=addopts=-s"}),
                ),
                permission_policy=policy,
            )
            assert r_kw_flag.ok is False
            assert r_kw_flag.error_type == "validation_error"

            # edit_file 修改后应保留原文件 LF 换行风格（不静默改写成 CRLF）
            assert b"\r\n" not in (sandbox.root / "src" / "calc.py").read_bytes()

    asyncio.run(_run())


def test_run_pytest_timeout_kills_entire_process_tree(tmp_path: Path) -> None:
    """验证 run_pytest 超时后强杀整棵进程树（连带干掉孙进程），且沙盒可无锁清理。"""
    repo = tmp_path / "hang_repo"
    repo.mkdir()
    (repo / "test_hang.py").write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n\n"
        "def test_spawns_grandchild_and_hangs():\n"
        "    grand = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "    Path('grandchild.pid').write_text(str(grand.pid), encoding='utf-8')\n"
        "    print('SPAWNED_GRANDCHILD', flush=True)\n"
        "    time.sleep(60)\n",
        encoding="utf-8",
    )

    grandchild_pid: int | None = None

    async def _run() -> None:
        nonlocal grandchild_pid
        with SandboxWorkspace(repo) as sandbox:
            registry = create_builtin_registry(sandbox, default_timeout_sec=1.5)
            result = await registry.execute(
                ToolCall(
                    id="hang_1",
                    name="run_pytest",
                    arguments_raw=json.dumps({"target": "test_hang.py", "timeout_sec": 1.5}),
                ),
                permission_policy=AutoApprovePolicy(),
            )
            assert result.ok is False
            assert result.error_type == "timeout"
            assert result.exit_code is None
            assert "killed_process_tree=True" in result.content

            pid_file = sandbox.root / "grandchild.pid"
            if pid_file.exists():
                grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())

    asyncio.run(_run())

    # 孙进程必须已被 taskkill /T（或 killpg）清理干净
    assert grandchild_pid is not None
    # 给 OS 极短时间回收进程表
    time.sleep(0.2)
    assert _is_pid_alive(grandchild_pid) is False


def test_three_tier_permissions_and_fail_closed(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    trace = JsonlTraceWriter(tmp_path / "traces", "run-perm-001")

    async def _run() -> None:
        with SandboxWorkspace(repo) as sandbox:
            registry = create_builtin_registry(sandbox)

            # 1. Interactive：只读与写入直通，不调用 input_fn；高危输入 'n' 或回车拒绝
            prompted: list[str] = []

            def _deny_input(prompt: str) -> str:
                prompted.append(prompt)
                return ""  # 直接回车，[y/N] 默认拒绝

            interactive_deny = InteractivePermissionPolicy(
                input_fn=_deny_input,
                write_guard=lambda _tool, args: (
                    "禁止修改测试文件" if str(args.get("path", "")).startswith("tests/") else None
                ),
            )

            r_read = await registry.execute(
                ToolCall(id="t1", name="read_file", arguments_raw=json.dumps({"path": "src/calc.py"})),
                permission_policy=interactive_deny,
                trace=trace,
                step=1,
            )
            assert r_read.ok is True
            assert len(prompted) == 0

            # write_guard 拦住改测试文件
            r_edit_test = await registry.execute(
                ToolCall(
                    id="t2",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {"path": "tests/test_calc.py", "old_text": "== 5", "new_text": "== -1"}
                    ),
                ),
                permission_policy=interactive_deny,
                trace=trace,
                step=2,
            )
            assert r_edit_test.ok is False
            assert r_edit_test.error_type == "permission_denied"
            assert "禁止修改测试文件" in r_edit_test.content

            # 高危工具直接回车 -> 默认拒绝
            r_pytest_deny = await registry.execute(
                ToolCall(id="t3", name="run_pytest", arguments_raw="{}"),
                permission_policy=interactive_deny,
                trace=trace,
                step=3,
            )
            assert r_pytest_deny.ok is False
            assert r_pytest_deny.error_type == "permission_denied"
            assert len(prompted) == 1

            # 2. EOFError（无终端）-> Fail-Closed 默认拒绝且不崩
            def _eof_input(_prompt: str) -> str:
                raise EOFError

            r_eof = await registry.execute(
                ToolCall(id="t4", name="run_pytest", arguments_raw="{}"),
                permission_policy=InteractivePermissionPolicy(input_fn=_eof_input),
            )
            assert r_eof.ok is False
            assert r_eof.error_type == "permission_denied"
            assert "EOF" in r_eof.content

            # 3. 等待确认超时 -> Fail-Closed 默认拒绝且不崩
            def _slow_input(_prompt: str) -> str:
                time.sleep(0.3)
                return "y"

            r_timeout = await registry.execute(
                ToolCall(id="t5", name="run_pytest", arguments_raw="{}"),
                permission_policy=InteractivePermissionPolicy(
                    input_fn=_slow_input,
                    confirm_timeout_sec=0.05,
                ),
            )
            assert r_timeout.ok is False
            assert r_timeout.error_type == "permission_denied"
            assert "超时" in r_timeout.content

            # 4. 显式输入 'y' -> 放行执行
            r_yes = await registry.execute(
                ToolCall(id="t6", name="run_pytest", arguments_raw="{}"),
                permission_policy=InteractivePermissionPolicy(input_fn=lambda _: "y"),
            )
            assert r_yes.error_type == "pytest_failed"  # 放行并真正执行了 pytest

            # 5. DenyHighRiskPolicy -> 拦截全部高危
            r_deny_all = await registry.execute(
                ToolCall(id="t7", name="run_pytest", arguments_raw="{}"),
                permission_policy=DenyHighRiskPolicy(),
            )
            assert r_deny_all.ok is False
            assert r_deny_all.error_type == "permission_denied"

            # 6. AutoApprovePolicy 仅放行白名单高危，未列白名单的高危工具仍拦截
            class DummyArgs(BaseModel):
                cmd: str

            async def _dummy_handler(_args: DummyArgs) -> ToolOutput:
                return ToolOutput(ok=True, content="ran")

            registry.register(
                ToolSpec(
                    name="danger_shell",
                    description="simulated dangerous tool",
                    args_model=DummyArgs,
                    permission_level=PermissionLevel.HIGH_RISK,
                    handler=_dummy_handler,
                )
            )
            r_not_whitelisted = await registry.execute(
                ToolCall(id="t8", name="danger_shell", arguments_raw='{"cmd": "rm -rf /"}'),
                permission_policy=AutoApprovePolicy(),
            )
            assert r_not_whitelisted.ok is False
            assert r_not_whitelisted.error_type == "permission_denied"

    asyncio.run(_run())
    events = read_trace(trace.path)
    # 3 次工具调用，每次都有 permission_check + tool_result 两条 Trace
    assert len(events) == 6
    assert [e.event_type for e in events] == [
        "permission_check",
        "tool_result",
        "permission_check",
        "tool_result",
        "permission_check",
        "tool_result",
    ]
