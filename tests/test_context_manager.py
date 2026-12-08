"""上下文管理单测：200KB 头尾截断、旧输出折叠保护窗口、协议安全与 A/B 开关对照。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_harness.config import AgentConfig
from agent_harness.context import ContextManager, ContextPolicy, truncate_head_tail
from agent_harness.loop import AgentLoop, LLMResponse, VerificationResult
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import Role, StopReason, ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.trace import read_trace


class _RecordingLLM:
    def __init__(self, script: Sequence[LLMResponse]) -> None:
        self._script = list(script)
        self.recorded_messages: list[list[dict[str, Any]]] = []

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        self.recorded_messages.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        return self._script.pop(0)


def test_truncate_head_tail_preserves_pytest_tail_and_respects_cap() -> None:
    """200KB 超长 pytest 输出截断后严格 <= max_chars，且完整保住开头与末尾关键 AssertionError。"""
    head_marker = "=== PYTEST SESSION START ==="
    middle_noise = "INFO: running verbose diagnostic step...\n" * 5_000  # ~200KB
    tail_marker = "AssertionError: assert -1 == 5\nFAILED tests/test_calc.py::test_add"
    huge_output = f"{head_marker}\n{middle_noise}\n{tail_marker}"
    assert len(huge_output) > 200_000

    res = truncate_head_tail(huge_output, max_chars=2_000, head_ratio=0.4)
    assert res.truncated is True
    assert res.final_chars <= 2_000
    assert len(res.text) == res.final_chars
    assert res.omitted_chars > 190_000
    assert head_marker in res.text
    assert tail_marker in res.text

    # 短文本不触发截断
    short_res = truncate_head_tail("ok passed", max_chars=2_000)
    assert short_res.truncated is False
    assert short_res.text == "ok passed"


def test_observation_masking_protects_recent_keeps_short_and_preserves_protocol() -> None:
    """验证折叠：保护最近 2 条、跳过过短旧输出、不修改原列表、不删 tool_call_id。"""
    cm = ContextManager(
        ContextPolicy(
            enable_observation_masking=True,
            keep_recent_tool_messages=2,
            protect_unique_read_files=0,
            min_chars_to_mask=200,
        )
    )
    long_old_1 = "OLD_FILE_CONTENT_" + ("A" * 1_500)
    short_old_2 = "已成功修改 1 处。"  # 很短，不应越折越长
    recent_3 = "RECENT_OUTPUT_3_" + ("B" * 1_200)
    recent_4 = "RECENT_OUTPUT_4_" + ("C" * 1_200)

    raw_messages: list[dict[str, Any]] = [
        {"role": Role.SYSTEM.value, "content": "sys"},
        {"role": Role.USER.value, "content": "fix bug"},
        {
            "role": Role.ASSISTANT.value,
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": "c2", "type": "function", "function": {"name": "edit_file", "arguments": "{}"}},
                {"id": "c3", "type": "function", "function": {"name": "grep", "arguments": "{}"}},
                {"id": "c4", "type": "function", "function": {"name": "run_pytest", "arguments": "{}"}},
            ],
        },
        {"role": Role.TOOL.value, "tool_call_id": "c1", "content": long_old_1},
        {"role": Role.TOOL.value, "tool_call_id": "c2", "content": short_old_2},
        {"role": Role.TOOL.value, "tool_call_id": "c3", "content": recent_3},
        {"role": Role.TOOL.value, "tool_call_id": "c4", "content": recent_4},
    ]

    masked = cm.prepare_messages_for_llm(raw_messages)

    # 仅 c1 被折叠，c2 太短跳过，c3/c4 在保护窗口内保留原文
    assert masked.masked_count == 1
    assert masked.chars_saved > 1_300
    assert len(masked.messages) == len(raw_messages)

    tool_msgs = [m for m in masked.messages if m["role"] == Role.TOOL.value]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2", "c3", "c4"]
    assert "已折叠历史工具输出：read_file" in tool_msgs[0]["content"]
    assert tool_msgs[1]["content"] == short_old_2
    assert tool_msgs[2]["content"] == recent_3
    assert tool_msgs[3]["content"] == recent_4

    # 原始 messages 未被原地篡改
    assert raw_messages[3]["content"] == long_old_1


def test_agent_loop_truncates_200kb_and_ab_toggles_observation_masking(tmp_path: Path) -> None:
    """在 AgentLoop 中对照开启/关闭折叠：单条大输出均被头尾截断，开启折叠显著降低后续请求字符数。"""
    repo = tmp_path / "big_repo"
    repo.mkdir()
    # 造 3 个大文件：f1 超过 200KB（触发截断），f2/f3 各约 3KB（用于触发历史折叠）
    (repo / "f1.txt").write_text(
        "HEADER_F1\n" + ("line_f1_payload_0123456789\n" * 8_000) + "TAIL_F1_END\n",
        encoding="utf-8",
    )
    (repo / "f2.txt").write_text("HEADER_F2\n" + ("line_f2_payload_0123456789\n" * 120), encoding="utf-8")
    (repo / "f3.txt").write_text("HEADER_F3\n" + ("line_f3_payload_0123456789\n" * 120), encoding="utf-8")

    def _make_script() -> list[LLMResponse]:
        return [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="read_file", arguments_raw='{"path":"f1.txt","start_line":1,"end_line":200}')]),
            LLMResponse(tool_calls=[ToolCall(id="c2", name="read_file", arguments_raw='{"path":"f2.txt","start_line":1,"end_line":200}')]),
            LLMResponse(tool_calls=[ToolCall(id="c3", name="read_file", arguments_raw='{"path":"f3.txt","start_line":1,"end_line":200}')]),
            LLMResponse(content="读取完毕。"),
        ]

    async def _run_variant(enable_masking: bool, run_id: str):
        cfg = AgentConfig(
            trace_dir=tmp_path / "traces",
            max_steps=6,
            max_tool_output_chars=1_500,
            enable_observation_masking=enable_masking,
            keep_recent_tool_messages=2,
            protect_unique_read_files=0,
        )
        llm = _RecordingLLM(_make_script())
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
            )
            summary = await loop.run("依次读取三个文件", run_id=run_id)
        return summary, llm

    sum_on, llm_on = asyncio.run(_run_variant(True, "ab-mask-on"))
    sum_off, llm_off = asyncio.run(_run_variant(False, "ab-mask-off"))

    assert sum_on.stop_reason == StopReason.COMPLETED
    assert sum_off.stop_reason == StopReason.COMPLETED

    # 第 4 步（读完 3 个文件后），开启折叠应把第 1 个工具结果折掉，而保留最近 2 个（f2/f3）
    step4_on_tools = [m for m in llm_on.recorded_messages[3] if m["role"] == Role.TOOL.value]
    step4_off_tools = [m for m in llm_off.recorded_messages[3] if m["role"] == Role.TOOL.value]
    assert "已折叠历史工具输出：read_file" in step4_on_tools[0]["content"]
    assert "已折叠历史工具输出" not in step4_on_tools[1]["content"]
    assert "已折叠历史工具输出" not in step4_on_tools[2]["content"]
    assert "已折叠历史工具输出" not in step4_off_tools[0]["content"]

    chars_on = sum(len(m["content"]) for m in step4_on_tools)
    chars_off = sum(len(m["content"]) for m in step4_off_tools)
    assert chars_on < chars_off

    # Trace 验证：开启版有 context_truncated + context_masked，关闭版无 context_masked
    events_on = read_trace(sum_on.trace_path)  # type: ignore[arg-type]
    events_off = read_trace(sum_off.trace_path)  # type: ignore[arg-type]
    assert any(e.event_type == "context_truncated" for e in events_on)
    assert any(e.event_type == "context_masked" for e in events_on)
    assert not any(e.event_type == "context_masked" for e in events_off)


def test_verifier_huge_failure_output_is_also_head_tail_truncated(tmp_path: Path) -> None:
    """考官独立运行 pytest 若吐出 200KB 失败日志，打回模型的反馈消息也必须做头尾截断。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")

    class _HugeFailVerifier:
        def __init__(self) -> None:
            self.calls = 0

        async def verify(self) -> VerificationResult:
            self.calls += 1
            if self.calls == 1:
                huge = "PYTEST_HEAD\n" + ("E  noisy traceback line\n" * 10_000) + "FINAL_ASSERT_FAIL"
                return VerificationResult(passed=False, reason="pytest_failed", exit_code=1, output=huge)
            return VerificationResult(passed=True, reason="pytest_passed", exit_code=0, output="1 passed")

    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=4, max_tool_output_chars=1_200)
    llm = _RecordingLLM([LLMResponse(content="done1"), LLMResponse(content="done2")])

    async def _run():
        with SandboxWorkspace(repo) as sb:
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=create_builtin_registry(sb),
                permission_policy=AutoApprovePolicy(),
                verifier=_HugeFailVerifier(),
            )
            return await loop.run("fix", run_id="ver-huge-trunc")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.COMPLETED
    # 第 2 步发给模型的 user 反馈应已被头尾截断且保住末尾关键断言
    feedback_msg = llm.recorded_messages[1][-1]["content"]
    assert len(feedback_msg) < 1_500
    assert "PYTEST_HEAD" in feedback_msg
    assert "FINAL_ASSERT_FAIL" in feedback_msg


def test_working_set_aware_masking_protects_fresh_files_and_masks_grep_and_edited_reads() -> None:
    """工作集感知折叠：保护最近 6 个未改源码文件防 6 文件抖动，但立即折叠 grep 大输出与已编辑文件的旧源码。"""
    cm = ContextManager(
        ContextPolicy(
            enable_observation_masking=True,
            keep_recent_tool_messages=2,
            protect_unique_read_files=6,
            min_chars_to_mask=100,
        )
    )
    grep_dump = "GREP_HUGE_DUMP_" + ("G" * 1_000)
    file_a_v1 = "FILE_A_V1_" + ("A" * 500)
    file_b = "FILE_B_" + ("B" * 500)
    file_c = "FILE_C_" + ("C" * 500)
    file_d = "FILE_D_" + ("D" * 500)
    edit_a_ok = "已成功修改 src/a.py"
    pytest_tail = "PYTEST_LATEST_" + ("P" * 400)

    messages: list[dict[str, Any]] = [
        {"role": Role.SYSTEM.value, "content": "sys"},
        {"role": Role.USER.value, "content": "fix 6-file bug"},
        {
            "role": Role.ASSISTANT.value,
            "content": None,
            "tool_calls": [
                {"id": "t_grep", "type": "function", "function": {"name": "grep", "arguments": '{"pattern":"."}'}},
                {"id": "t_a", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"src/a.py"}'}},
                {"id": "t_b", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"src/b.py"}'}},
                {"id": "t_c", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"src/c.py"}'}},
                {"id": "t_d", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"src/d.py"}'}},
                {"id": "t_edit_a", "type": "function", "function": {"name": "edit_file", "arguments": '{"path":"src/a.py"}'}},
                {"id": "t_pytest", "type": "function", "function": {"name": "run_pytest", "arguments": '{}'}},
            ],
        },
        {"role": Role.TOOL.value, "tool_call_id": "t_grep", "content": grep_dump},
        {"role": Role.TOOL.value, "tool_call_id": "t_a", "content": file_a_v1},
        {"role": Role.TOOL.value, "tool_call_id": "t_b", "content": file_b},
        {"role": Role.TOOL.value, "tool_call_id": "t_c", "content": file_c},
        {"role": Role.TOOL.value, "tool_call_id": "t_d", "content": file_d},
        {"role": Role.TOOL.value, "tool_call_id": "t_edit_a", "content": edit_a_ok},
        {"role": Role.TOOL.value, "tool_call_id": "t_pytest", "content": pytest_tail},
    ]

    masked = cm.prepare_messages_for_llm(messages)
    by_id = {m["tool_call_id"]: m["content"] for m in masked.messages if m["role"] == Role.TOOL.value}

    # grep 大输出和已被 edit_file 改过的旧 src/a.py 均应立即折叠
    assert "已折叠历史工具输出：grep" in by_id["t_grep"]
    assert "已折叠历史工具输出：read_file" in by_id["t_a"]
    # 其余尚未修改的活跃工作集文件（b/c/d）与末尾 2 条（edit_a/pytest）全部完整保留，零抖动！
    assert by_id["t_b"] == file_b
    assert by_id["t_c"] == file_c
    assert by_id["t_d"] == file_d
    assert by_id["t_pytest"] == pytest_tail
    assert masked.masked_count == 2
