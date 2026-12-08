"""异步 Agent Loop、6 种终态熔断、消息协议对齐与 JSONL Trace 单测。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_harness.cli import make_cli_event_printer
from agent_harness.config import AgentConfig
from agent_harness.loop import AgentLoop, LLMResponse, PytestCompletionVerifier, RetryPolicy
from agent_harness.loop.engine import _detect_loop_pattern, _extract_coarse_read_targets, _turn_signature
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import Role, StopReason, TokenUsage, ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.trace import read_trace


class FakeLLMClient:
    """按预设剧本回放响应的离线假模型，同时记录每次收到的 messages 供协议校验。"""

    def __init__(self, script: Sequence[LLMResponse | Exception]) -> None:
        self._script = list(script)
        self.recorded_messages: list[list[dict[str, Any]]] = []
        self.call_count = 0

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        # 深拷贝快照，避免后续 append 影响历史检查
        self.recorded_messages.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        self.call_count += 1
        if not self._script:
            raise AssertionError("FakeLLMClient 剧本已耗尽，Agent Loop 多发了未预期请求")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _make_buggy_repo(base: Path) -> Path:
    repo = base / "buggy_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a - b  # bug\n",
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


def test_agent_loop_end_to_end_self_healing_multi_tool_and_completed(tmp_path: Path) -> None:
    """完整跑通：参数报错自愈 -> 同轮双工具消息对齐 -> 修复 Bug -> pytest 通过 -> COMPLETED。"""
    repo = _make_buggy_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=10, max_cost_usd=0.50)

    fake_llm = FakeLLMClient(
        [
            # 第 1 步：故意填错参数名 file_path，验证报错回传自愈
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="read_file",
                        arguments_raw=json.dumps({"file_path": "src/calc.py"}),
                    )
                ],
                usage=TokenUsage(prompt_tokens=100, completion_tokens=20, total_tokens=120, cost_usd=0.001),
            ),
            # 第 2 步：自愈成功，且单轮并行发出 2 个工具调用（grep + read_file）
            LLMResponse(
                tool_calls=[
                    ToolCall(id="c2a", name="grep", arguments_raw=json.dumps({"pattern": "bug"})),
                    ToolCall(id="c2b", name="read_file", arguments_raw=json.dumps({"path": "src/calc.py"})),
                ],
                usage=TokenUsage(prompt_tokens=150, completion_tokens=30, total_tokens=180, cost_usd=0.002),
            ),
            # 第 3 步：精确修复 Bug
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="edit_file",
                        arguments_raw=json.dumps(
                            {
                                "path": "src/calc.py",
                                "old_text": "    return a - b  # bug",
                                "new_text": "    return a + b",
                            }
                        ),
                    )
                ],
                usage=TokenUsage(prompt_tokens=200, completion_tokens=40, total_tokens=240, cost_usd=0.003),
            ),
            # 第 4 步：跑 pytest 验证通过
            LLMResponse(
                tool_calls=[ToolCall(id="c4", name="run_pytest", arguments_raw="{}")],
                usage=TokenUsage(prompt_tokens=220, completion_tokens=20, total_tokens=240, cost_usd=0.002),
            ),
            # 第 5 步：给出最终总结，停止调用工具
            LLMResponse(
                content="已将 src/calc.py 中的减号修复为加号，pytest 全部通过。",
                usage=TokenUsage(prompt_tokens=260, completion_tokens=30, total_tokens=290, cost_usd=0.002),
                finish_reason="stop",
            ),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            registry = create_builtin_registry(sandbox)
            loop = AgentLoop(
                config=cfg,
                llm=fake_llm,
                registry=registry,
                permission_policy=AutoApprovePolicy(),
            )
            return await loop.run("请修复 calc.py 的加法 Bug 并跑测试验证", run_id="run-e2e-001")

    summary = asyncio.run(_run())

    assert summary.stop_reason == StopReason.COMPLETED
    assert "修复为加号" in summary.final_answer
    assert summary.budget.steps_used == 5
    assert summary.budget.total_tokens == 1070
    assert summary.budget.consecutive_validation_errors == 0  # 自愈后必须清零
    # 源仓库必须未被污染
    assert "a - b" in (repo / "src" / "calc.py").read_text(encoding="utf-8")

    # 校验第 3 步传给模型的消息历史：第 2 步的 assistant(2 tool_calls) 后必须紧跟 2 条对应 tool 消息
    step3_msgs = fake_llm.recorded_messages[2]
    assert step3_msgs[-3]["role"] == Role.ASSISTANT.value
    assert len(step3_msgs[-3]["tool_calls"]) == 2
    assert step3_msgs[-2]["role"] == Role.TOOL.value
    assert step3_msgs[-2]["tool_call_id"] == "c2a"
    assert step3_msgs[-1]["role"] == Role.TOOL.value
    assert step3_msgs[-1]["tool_call_id"] == "c2b"

    # 校验 JSONL Trace 完整性
    assert summary.trace_path is not None
    events = read_trace(summary.trace_path)
    event_types = [e.event_type for e in events]
    assert event_types[0] == "run_started"
    assert event_types[-1] == "run_finished"
    assert "tool_call" in event_types
    assert "permission_check" in event_types
    assert "tool_result" in event_types


def test_agent_loop_triggers_validation_exhausted(tmp_path: Path) -> None:
    """连续 3 次不同错误参数校验失败 -> VALIDATION_EXHAUSTED 熔断。"""
    repo = _make_buggy_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_validation_retries=3, max_steps=10)

    fake_llm = FakeLLMClient(
        [
            LLMResponse(tool_calls=[ToolCall(id="v1", name="read_file", arguments_raw='{"bad1": 1}')]),
            LLMResponse(tool_calls=[ToolCall(id="v2", name="read_file", arguments_raw='{"bad2": 2}')]),
            LLMResponse(tool_calls=[ToolCall(id="v3", name="read_file", arguments_raw='{"bad3": 3}')]),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=fake_llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
            )
            return await loop.run("test validation limit", run_id="run-val-exhausted")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.VALIDATION_EXHAUSTED
    assert summary.budget.consecutive_validation_errors == 3
    assert summary.budget.steps_used == 3


def test_agent_loop_detects_repeated_calls_ignoring_json_key_order(tmp_path: Path) -> None:
    """连续 3 轮相同工具调用（即使 JSON 字段顺序不同）-> LOOP_DETECTED 提前刹车。"""
    repo = _make_buggy_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", loop_repeat_threshold=3, max_steps=10)

    fake_llm = FakeLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(id="r1", name="read_file", arguments_raw='{"path": "src/calc.py", "start_line": 1}')
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(id="r2", name="read_file", arguments_raw='{"start_line": 1, "path": "src/calc.py"}')
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(id="r3", name="read_file", arguments_raw='{"path": "src/calc.py", "start_line": 1}')
                ]
            ),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=fake_llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
            )
            return await loop.run("test loop detection", run_id="run-loop-detect")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.LOOP_DETECTED
    assert summary.budget.steps_used == 3

    events = read_trace(summary.trace_path)  # type: ignore[arg-type]
    # 第 3 轮应直接拦截，不应真正执行第 3 次 read_file
    tool_calls_executed = [e for e in events if e.event_type == "tool_call"]
    assert len(tool_calls_executed) == 2
    assert any(
        e.event_type == "guardrail_triggered" and e.payload["reason"] == "loop_detected"
        for e in events
    )


def test_agent_loop_stops_on_max_steps(tmp_path: Path) -> None:
    """跑满 max_steps 仍未给出终态答复 -> MAX_STEPS 熔断。"""
    repo = _make_buggy_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=2)

    fake_llm = FakeLLMClient(
        [
            LLMResponse(tool_calls=[ToolCall(id="s1", name="grep", arguments_raw='{"pattern": "add"}')]),
            LLMResponse(tool_calls=[ToolCall(id="s2", name="read_file", arguments_raw='{"path": "src/calc.py"}')]),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=fake_llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
            )
            return await loop.run("test max steps", run_id="run-max-steps")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.MAX_STEPS
    assert summary.budget.steps_used == 2


def test_agent_loop_stops_on_max_cost(tmp_path: Path) -> None:
    """单轮调用后累计费用越过 max_cost_usd -> 立刻触发 MAX_COST 熔断不再继续。"""
    repo = _make_buggy_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=10, max_cost_usd=0.05)

    fake_llm = FakeLLMClient(
        [
            LLMResponse(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments_raw='{"path": "src/calc.py"}')],
                usage=TokenUsage(prompt_tokens=10_000, completion_tokens=5_000, total_tokens=15_000, cost_usd=0.06),
            ),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=fake_llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
            )
            return await loop.run("test max cost", run_id="run-max-cost")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.MAX_COST
    assert summary.budget.total_cost_usd == 0.06
    assert fake_llm.call_count == 1


def test_agent_loop_handles_llm_exception_cleanly(tmp_path: Path) -> None:
    """LLM 网络异常不击穿主流程，写入 llm_error Trace 并返回 StopReason.ERROR。"""
    repo = _make_buggy_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=5)
    fake_llm = FakeLLMClient([ConnectionError("simulated network down")])

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=fake_llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
                retry_policy=RetryPolicy(max_retries=0),
            )
            return await loop.run("test llm error", run_id="run-llm-err")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.ERROR
    assert "ConnectionError" in summary.final_answer

    events = read_trace(summary.trace_path)  # type: ignore[arg-type]
    assert any(e.event_type == "llm_error" for e in events)
    assert events[-1].event_type == "run_finished"


def test_agent_loop_detects_periodic_three_file_thrashing_and_line_range_reread(tmp_path: Path) -> None:
    """验证升级后的周期振荡检测：即使模型按 A->B->C->A->B->C 交替且换着行号重读，也能提前熔断。"""
    repo = _make_buggy_repo(tmp_path)
    (repo / "src" / "extra.py").write_text("Y = 2\n", encoding="utf-8")
    cfg = AgentConfig(trace_dir=tmp_path / "traces", loop_repeat_threshold=3, max_steps=15)

    # 模拟真实评测中遇到的 3 文件循环重读（且每次故意改 end_line 绕过精确参数判重）
    fake_llm = FakeLLMClient(
        [
            LLMResponse(tool_calls=[ToolCall(id="t1", name="read_file", arguments_raw='{"path": "src/calc.py", "start_line": 1, "end_line": 50}')]),
            LLMResponse(tool_calls=[ToolCall(id="t2", name="read_file", arguments_raw='{"path": "tests/test_calc.py", "start_line": 1, "end_line": 50}')]),
            LLMResponse(tool_calls=[ToolCall(id="t3", name="read_file", arguments_raw='{"path": "src/extra.py", "start_line": 1, "end_line": 50}')]),
            LLMResponse(tool_calls=[ToolCall(id="t4", name="read_file", arguments_raw='{"path": "src/calc.py", "start_line": 1, "end_line": 40}')]),
            LLMResponse(tool_calls=[ToolCall(id="t5", name="read_file", arguments_raw='{"path": "tests/test_calc.py", "start_line": 1, "end_line": 40}')]),
            LLMResponse(tool_calls=[ToolCall(id="t6", name="read_file", arguments_raw='{"path": "src/calc.py", "start_line": 1, "end_line": 30}')]),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=fake_llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
            )
            return await loop.run("test thrashing detection", run_id="run-thrash-detect")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.LOOP_DETECTED
    assert summary.budget.steps_used == 6  # 第 6 步立刻刹住，不再空烧满 15 步！


def test_read_only_window_allows_non_overlapping_pages() -> None:
    arguments = [
        ("read_file", {"path": "src/large.py", "start_line": 1, "end_line": 200}),
        ("read_file", {"path": "src/helpers.py"}),
        ("read_file", {"path": "src/large.py", "start_line": 201, "end_line": 400}),
        ("grep", {"pattern": "class ", "path": "src"}),
        ("read_file", {"path": "src/large.py", "start_line": 401, "end_line": 600}),
        ("list_files", {"path": "tests"}),
    ]
    calls = [
        [ToolCall(id=f"t{step}", name=name, arguments_raw=json.dumps(args))]
        for step, (name, args) in enumerate(arguments)
    ]
    assert _detect_loop_pattern(
        [_turn_signature(turn) for turn in calls],
        [_extract_coarse_read_targets(turn) for turn in calls],
        repeat_threshold=3,
    ) is None


def test_agent_loop_live_event_callback_for_cli_echo(tmp_path: Path) -> None:
    """验证 CLI 实时回显回调覆盖 tool / context_masked / verifier 事件，且默认 None 时保持静默。"""
    repo = _make_buggy_repo(tmp_path)
    (repo / "src" / "notes.txt").write_text("LONG_CONTENT " * 40, encoding="utf-8")
    cfg = AgentConfig(
        trace_dir=tmp_path / "traces",
        max_steps=6,
        enable_observation_masking=True,
        keep_recent_tool_messages=1,
        protect_unique_read_files=0,
    )

    fake_llm = FakeLLMClient(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="read_file", arguments_raw='{"path":"src/notes.txt"}')]),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="edit_file",
                        arguments_raw=json.dumps(
                            {"path": "src/calc.py", "old_text": "return a - b  # bug", "new_text": "return a + b"}
                        ),
                    )
                ]
            ),
            LLMResponse(content="修复完成。"),
        ]
    )

    echoed: list[str] = []

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=fake_llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
                verifier=PytestCompletionVerifier(sandbox),
                on_event=make_cli_event_printer(print_fn=echoed.append),
            )
            return await loop.run("修复 calc.py", run_id="run-cli-echo")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.COMPLETED
    assert any("[Step 1] tool: read_file(src/notes.txt) -> ok" in line for line in echoed)
    assert any("[Step 2] tool: edit_file(src/calc.py) -> ok" in line for line in echoed)
    assert any("[Step 3] context: masked 1 old tool message" in line for line in echoed)
    assert any("[Step 3] verifier: pytest -> PASSED (hash verified)" in line for line in echoed)


