"""真实跨进程 stdio MCP Server / Client 桥接集成单测。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_harness.config import AgentConfig
from agent_harness.loop import AgentLoop, LLMResponse, PytestCompletionVerifier, make_no_test_edit_guard
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import StopReason, ToolCall
from agent_harness.tools import (
    AutoApprovePolicy,
    PermissionLevel,
    StdioMCPClient,
    create_builtin_registry,
)
from agent_harness.trace import JsonlTraceWriter, read_trace


class _ScriptLLM:
    def __init__(self, script: Sequence[LLMResponse]) -> None:
        self._script = list(script)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        return self._script.pop(0)


def _make_sample_repo(base: Path) -> Path:
    repo = base / "mcp_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a - b  # mcp bug\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n",
        encoding="utf-8",
        newline="\n",
    )
    return repo


def test_mcp_stdio_discovery_calls_security_and_self_healing(tmp_path: Path) -> None:
    """真实拉起 stdio MCP Server 子进程：验证工具发现、跨进程调用、路径穿越拦截与参数校验自愈。"""
    repo = _make_sample_repo(tmp_path)
    trace = JsonlTraceWriter(tmp_path / "traces", "mcp-bridge-001")

    async def _run() -> None:
        with SandboxWorkspace(repo) as sandbox:
            registry = create_builtin_registry(sandbox)
            policy = AutoApprovePolicy()

            async with StdioMCPClient.for_readonly_sandbox(sandbox.root, call_timeout_sec=15.0) as client:
                discovered = await client.register_into(registry, replace=True)
                assert sorted(discovered) == ["grep", "read_file"]

                # 确认已平滑替换进 ToolRegistry 且权限保持 READ_ONLY
                assert registry.get("read_file") is not None
                assert registry.get("read_file").permission_level == PermissionLevel.READ_ONLY  # type: ignore[union-attr]
                assert "通过 MCP" in registry.get("read_file").description  # type: ignore[union-attr]
                tool_names = [t["function"]["name"] for t in registry.to_openai_tools()]
                assert set(tool_names) == {"list_files", "read_file", "grep", "edit_file", "run_pytest"}

                # 1. 跨进程 MCP grep 成功
                r_grep = await registry.execute(
                    ToolCall(id="m1", name="grep", arguments_raw=json.dumps({"pattern": "mcp bug"})),
                    permission_policy=policy,
                    trace=trace,
                    step=1,
                )
                assert r_grep.ok is True
                assert "src/calc.py:2:" in r_grep.content

                # 2. 跨进程 MCP read_file 成功
                r_read = await registry.execute(
                    ToolCall(
                        id="m2",
                        name="read_file",
                        arguments_raw=json.dumps({"path": "src/calc.py", "start_line": 1, "end_line": 2}),
                    ),
                    permission_policy=policy,
                    trace=trace,
                    step=2,
                )
                assert r_read.ok is True
                assert "L2:     return a - b  # mcp bug" in r_read.content

                # 3. 跨进程 MCP 路径穿越 -> 服务端 resolve_path 拦截，桥接层精确还原 path_violation
                r_escape = await registry.execute(
                    ToolCall(
                        id="m3",
                        name="read_file",
                        arguments_raw=json.dumps({"path": "../../.env"}),
                    ),
                    permission_policy=policy,
                    trace=trace,
                    step=3,
                )
                assert r_escape.ok is False
                assert r_escape.error_type == "path_violation"

                # 4. 错填参数 file_path -> 客户端动态 Pydantic extra="forbid" 拦截返回 validation_error
                r_bad_arg = await registry.execute(
                    ToolCall(
                        id="m4",
                        name="read_file",
                        arguments_raw=json.dumps({"file_path": "src/calc.py"}),
                    ),
                    permission_policy=policy,
                    trace=trace,
                    step=4,
                )
                assert r_bad_arg.ok is False
                assert r_bad_arg.error_type == "validation_error"

    asyncio.run(_run())
    events = read_trace(trace.path)
    assert any(e.event_type == "tool_result" and e.payload["error_type"] == "path_violation" for e in events)
    assert any(e.event_type == "tool_result" and e.payload["error_type"] == "validation_error" for e in events)


def test_agent_loop_end_to_end_with_mcp_readonly_tools(tmp_path: Path) -> None:
    """AgentLoop 零改动跑通：MCP grep/read_file + 本地 edit_file + 客观 pytest 验收 COMPLETED。"""
    repo = _make_sample_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=6)

    llm = _ScriptLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(id="c1", name="grep", arguments_raw=json.dumps({"pattern": "mcp bug"}))
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(id="c2", name="read_file", arguments_raw=json.dumps({"path": "src/calc.py"}))
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="edit_file",
                        arguments_raw=json.dumps(
                            {
                                "path": "src/calc.py",
                                "old_text": "    return a - b  # mcp bug",
                                "new_text": "    return a + b",
                            }
                        ),
                    )
                ]
            ),
            LLMResponse(content="已通过 MCP 定位并修复 calc.py Bug。"),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            registry = create_builtin_registry(sandbox)
            verifier = PytestCompletionVerifier(sandbox)
            policy = AutoApprovePolicy(write_guard=make_no_test_edit_guard(sandbox))

            async with StdioMCPClient.for_readonly_sandbox(sandbox.root, call_timeout_sec=15.0) as client:
                await client.register_into(registry, replace=True)
                loop = AgentLoop(
                    config=cfg,
                    llm=llm,
                    registry=registry,
                    permission_policy=policy,
                    verifier=verifier,
                )
                return await loop.run("修复 calc.py 的加法 Bug", run_id="mcp-e2e-001")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.COMPLETED
    assert summary.budget.steps_used == 4
    events = read_trace(summary.trace_path)  # type: ignore[arg-type]
    assert any(e.event_type == "verifier_check" and e.payload["passed"] is True for e in events)
