"""v2 模块 2：5 类故障注入场景全套自动化回归单测 + 正常编辑后重读零误杀校验。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any

from agent_harness.config import AgentConfig
from agent_harness.loop import AgentLoop, LLMResponse
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import StopReason, TokenUsage, ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry


_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "fault_injection.py"


def _load_fault_script_module():
    spec = importlib.util.spec_from_file_location("fault_injection_script", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_all_five_fault_injection_scenarios_pass(tmp_path: Path) -> None:
    """端到端跑通全部 5 类确定性故障注入场景并核验关键指标与落盘 Trace。"""
    mod = _load_fault_script_module()
    results = asyncio.run(mod.run_all_fault_scenarios(tmp_path / "fault_traces"))

    assert len(results) == 5
    for res in results:
        assert res.passed is True, f"故障场景 {res.scenario_id} 未通过: {res.summary}"
        assert Path(res.trace_path).exists()

    summary_file = tmp_path / "fault_traces" / "fault_summary.json"
    assert summary_file.exists()
    parsed = json.loads(summary_file.read_text(encoding="utf-8"))
    assert len(parsed) == 5


def test_rereading_file_after_edit_resets_redundant_read_counter(tmp_path: Path) -> None:
    """防误杀回归：每次 edit_file 成功修改文件后重新 read_file 核对内容，必须清零重读计数且绝不误熔断。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8", newline="\n")

    class _FakeLLM:
        def __init__(self, responses: list[LLMResponse]) -> None:
            self._responses = list(responses)

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> LLMResponse:
            return self._responses.pop(0)

    usage = TokenUsage(prompt_tokens=50, completion_tokens=10, total_tokens=60, cost_usd=0.0001)
    llm = _FakeLLM(
        [
            # 第 1 次读 -> 改 1 -> 第 2 次读 -> 改 2 -> 第 3 次读 -> 改 3 -> 第 4 次读 -> 完成
            LLMResponse(tool_calls=[ToolCall(id="r1", name="read_file", arguments_raw='{"path":"app.py"}')], usage=usage),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="e1",
                        name="edit_file",
                        arguments_raw='{"path":"app.py","old_text":"x = 1","new_text":"x = 2"}',
                    )
                ],
                usage=usage,
            ),
            LLMResponse(tool_calls=[ToolCall(id="r2", name="read_file", arguments_raw='{"path":"app.py"}')], usage=usage),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="e2",
                        name="edit_file",
                        arguments_raw='{"path":"app.py","old_text":"x = 2","new_text":"x = 3"}',
                    )
                ],
                usage=usage,
            ),
            LLMResponse(tool_calls=[ToolCall(id="r3", name="read_file", arguments_raw='{"path":"app.py"}')], usage=usage),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="e3",
                        name="edit_file",
                        arguments_raw='{"path":"app.py","old_text":"x = 3","new_text":"x = 4"}',
                    )
                ],
                usage=usage,
            ),
            LLMResponse(tool_calls=[ToolCall(id="r4", name="read_file", arguments_raw='{"path":"app.py"}')], usage=usage),
            LLMResponse(content="多轮修改与复查全部完成。", usage=usage),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sb:
            cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=10, max_redundant_reads=3)
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=create_builtin_registry(sb),
                permission_policy=AutoApprovePolicy(),
            )
            return await loop.run("迭代修改 app.py", run_id="edit-resets-read-counter")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.COMPLETED
    assert summary.budget.steps_used == 8


def test_paginated_reading_large_file_not_misclassified_as_redundant_read(tmp_path: Path) -> None:
    """防误杀回归：按页顺序读取 900 行大文件（1-200 / 201-400 / 401-600 / 601-800 / 801-900）区间不重叠，绝不误触发重复读熔断。"""
    repo = tmp_path / "big_file_repo"
    repo.mkdir()
    (repo / "large.py").write_text(
        "\n".join(f"line_{i} = {i}" for i in range(1, 901)) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    class _FakeLLM:
        def __init__(self, responses: list[LLMResponse]) -> None:
            self._responses = list(responses)

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> LLMResponse:
            return self._responses.pop(0)

    usage = TokenUsage(prompt_tokens=60, completion_tokens=15, total_tokens=75, cost_usd=0.0001)
    llm = _FakeLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="p1", name="read_file", arguments_raw='{"path":"large.py","start_line":1,"end_line":200}')], usage=usage),
            LLMResponse(tool_calls=[ToolCall(id="p2", name="read_file", arguments_raw='{"path":"large.py","start_line":201,"end_line":400}')], usage=usage),
            LLMResponse(tool_calls=[ToolCall(id="p3", name="read_file", arguments_raw='{"path":"large.py","start_line":401,"end_line":600}')], usage=usage),
            LLMResponse(tool_calls=[ToolCall(id="p4", name="read_file", arguments_raw='{"path":"large.py","start_line":601,"end_line":800}')], usage=usage),
            LLMResponse(tool_calls=[ToolCall(id="p5", name="read_file", arguments_raw='{"path":"large.py","start_line":801,"end_line":900}')], usage=usage),
            LLMResponse(content="已完整分页读完 900 行大文件。", usage=usage),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sb:
            cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=10, max_redundant_reads=3)
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=create_builtin_registry(sb),
                permission_policy=AutoApprovePolicy(),
            )
            return await loop.run("通读 large.py", run_id="paginate-large-file-ok")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.COMPLETED
    assert summary.budget.steps_used == 6
