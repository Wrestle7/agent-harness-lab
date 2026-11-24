"""W1 第一步：项目骨架、强类型配置、核心契约与 JSONL Trace 基础单测。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_harness.cli import main as cli_main
from agent_harness.config import AgentConfig
from agent_harness.schemas import (
    BudgetState,
    RunSummary,
    StopReason,
    TokenUsage,
    ToolCall,
    ToolResult,
)
from agent_harness.trace import JsonlTraceWriter, read_trace


def test_config_masks_api_key_and_loads_from_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DEEPSEEK_API_KEY=sk-from-dotenv\nAGENT_MAX_STEPS=15\nAGENT_MAX_COST_USD=0.80\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("AGENT_MAX_STEPS", raising=False)
    monkeypatch.delenv("AGENT_MAX_COST_USD", raising=False)

    cfg = AgentConfig.from_env(env_file=env_file)
    assert cfg.has_api_key is True
    assert cfg.max_steps == 15
    assert cfg.max_cost_usd == pytest.approx(0.80)
    # 确认 SecretStr 不会在 str()/repr() 中泄露明文 Key
    assert "sk-from-dotenv" not in repr(cfg)
    assert "sk-from-dotenv" not in str(cfg)


def test_config_rejects_invalid_guardrails() -> None:
    with pytest.raises(ValidationError):
        AgentConfig(max_steps=0)

    with pytest.raises(ValidationError):
        AgentConfig(max_cost_usd=-0.1)

    with pytest.raises(ValidationError):
        AgentConfig(unknown_field="should_fail")  # type: ignore[call-arg]


def test_budget_state_accumulates_token_usage_and_cost() -> None:
    cfg = AgentConfig()
    budget = BudgetState()

    cost = cfg.estimate_cost_usd(prompt_tokens=100_000, completion_tokens=10_000)
    usage = TokenUsage(
        prompt_tokens=100_000,
        completion_tokens=10_000,
        total_tokens=110_000,
        cost_usd=cost,
    )
    budget.record_usage(usage)

    assert budget.total_tokens == 110_000
    assert budget.total_cost_usd == pytest.approx(0.038, abs=1e-6)


def test_schemas_and_jsonl_trace_roundtrip(tmp_path: Path) -> None:
    writer = JsonlTraceWriter(trace_dir=tmp_path, run_id="run-smoke-001")
    call = ToolCall(id="call_1", name="read_file", arguments_raw='{"path": "app.py"}')
    result = ToolResult(
        tool_call_id="call_1",
        name="read_file",
        ok=True,
        content="print('hello')",
        duration_ms=12.5,
    )

    writer.write_event(step=1, event_type="tool_call", payload=call.model_dump())
    writer.write_event(step=1, event_type="tool_result", payload=result.model_dump())

    events = read_trace(writer.path)
    assert len(events) == 2
    assert events[0].event_type == "tool_call"
    assert events[0].payload["name"] == "read_file"
    assert events[1].event_type == "tool_result"
    assert events[1].payload["ok"] is True

    summary = RunSummary(
        run_id="run-smoke-001",
        stop_reason=StopReason.COMPLETED,
        final_answer="fixed",
        trace_path=str(writer.path),
    )
    assert summary.stop_reason == StopReason.COMPLETED


def test_cli_doctor_runs_cleanly(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    missing_env = tmp_path / "nonexistent.env"
    exit_code = cli_main(["--env-file", str(missing_env), "doctor"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "agent-harness-lab" in captured.out
    assert "Status:        OK" in captured.out
