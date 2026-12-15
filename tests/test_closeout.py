"""使用自建限流题、实际工具、文件检查点与真实子进程验证收尾，不需要模型。"""
import json
from pathlib import Path

import pytest

from agent_harness.cli import build_parser
from agent_harness.closeout import CloseoutConfig, CloseoutState, Requirement, budget_advice
from agent_harness.config import AgentConfig
from agent_harness.evals.runner import closeout_metrics
from agent_harness.loop import PytestCompletionVerifier, make_no_test_edit_guard
from agent_harness.loop.checkpoint import Checkpoint, Cursor
from agent_harness.loop.completion import CompletionController
from agent_harness.loop.coverage import verify_requirements
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import BudgetState, ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.tools.permissions import DenyHighRiskPolicy
from agent_harness.trace import JsonlTraceWriter, read_trace

TASK = Path(__file__).resolve().parents[1] / "benchmarks" / "task_01_rate_limiter"
QUOTA = "tests/test_limiter.py::test_enforces_exact_max_requests"
EXPIRY = "tests/test_limiter.py::test_exact_window_boundary_expires_old_event"
ITEMS = (Requirement(id="quota", text="请求不得超额", tests=(QUOTA,)),
         Requirement(id="expiry", text="卡在窗口边界时过期", tests=(EXPIRY,)),
         Requirement(id="manual", text="人工复核复杂度"))
OPTIONS = CloseoutConfig(coverage=True, requirements=ITEMS, hint=True, budget="adaptive")


def controller(box, tmp_path, options=OPTIONS, policy=None):
    return CompletionController(
        AgentConfig(provider="ark", closeout=options, max_steps=10), "修复窗口限流", box,
        PytestCompletionVerifier(box), policy or AutoApprovePolicy(write_guard=make_no_test_edit_guard(box)),
        JsonlTraceWriter(tmp_path, "local"),
    )


async def tool(c, step, name, **args):
    call = ToolCall(id=f"tool-{step}-{name}", name=name, arguments_raw=json.dumps(args))
    result = await create_builtin_registry(c.box).execute(
        call, permission_policy=c.policy, step=step, trace=c.trace)
    assert result.ok, result.content
    c.observe(step, call, result)


async def fix_quota(c, step=1):
    await tool(c, step, "edit_file", path="src/limiter.py",
               old_text="len(bucket) > self.max_requests", new_text="len(bucket) >= self.max_requests")


async def fix_expiry(c, step=3):
    await tool(c, step, "edit_file", path="src/limiter.py",
               old_text="bucket[0]) > self.window_seconds", new_text="bucket[0]) >= self.window_seconds")


def test_options_and_unmapped_checklist():
    parser = build_parser()
    args = parser.parse_args(["run", "--repo", ".", "--completion-hint", "--tail-budget", "adaptive"])
    assert args.completion_hint and not args.coverage and args.tail_budget == "adaptive"
    assert not CloseoutConfig().enabled
    raw = CloseoutConfig(coverage=True).checklist("修复额度。保留既有 API。")
    assert len(raw) == 2 and not any(r.tests for r in raw)
    with pytest.raises(ValueError):
        CloseoutConfig(coverage=True, requirements=ITEMS + ITEMS)
    assert closeout_metrics([])["premature_rate"] is None
    assert closeout_metrics([])["tokens_per_pass"] is None


@pytest.mark.parametrize("node", [
    "../tests/test_limiter.py::test_usage", "hidden_tests/test_hidden.py::test_usage",
    "-k/test_limiter.py::test_usage", "test_limiter.py::test_usage -q", "test_limiter.py",
])
def test_public_nodes_only(node):
    with pytest.raises(ValueError):
        Requirement(id="quota", text="不得超额", tests=(node,))


def test_fixed_and_dynamic_cost_pressure():
    state = CloseoutState()
    assert budget_advice("off", state, 1, 0, 1, 0) is None
    assert budget_advice("fixed", state, 6, 0, 1, 0) is None
    assert budget_advice("adaptive", state, 6, 0, 1, 0).phase == "focus"
    state.invalidate(2)
    advice = budget_advice("adaptive", state, 10, 0.75, 1, 3)
    assert advice.phase == "verify" and advice.affordable == 1
    state.observe_public(False, 3)
    assert budget_advice("adaptive", state, 4, 0, 1, 3).phase == "repair"
    state.observe_public(True, 4)
    assert budget_advice("adaptive", state, 2, 0, 1, 4).phase == "deliver"
    assert budget_advice("adaptive", state, 0, 0, 1, 4) is None


async def test_targeted_pass_does_not_license_delivery(tmp_path):
    with SandboxWorkspace(TASK) as box:
        c = controller(box, tmp_path)
        await fix_quota(c)
        await tool(c, 2, "run_pytest", target=QUOTA)
        assert "未通过" in await c.after_tools(2)
        assert c.state.public is False and c.state.proactive_runs == 1
        assert "停止调用工具" not in c.before_request(3, BudgetState())
        assert not (await c.submit(3)).passed
        assert c.state.rejected == 1
        await fix_expiry(c, 4)
        await tool(c, 5, "run_pytest")
        await c.after_tools(5)
        assert c.state.verified == 2 and c.state.revision == 2
        assert "停止调用工具" in c.before_request(6, BudgetState())
        assert "停止调用工具" not in c.before_request(7, BudgetState())
        assert (await c.submit(7)).passed
        assert c.state.coverage_runs == 1 and c.state.evidence["manual"].status == "unverified"
        assert c.state.public_runs == 3 and c.state.hint_count == 1
        assert sum(e.event_type == "completion_hint" for e in read_trace(c.trace.path)) == 1


async def test_b_can_surface_independent_gaps_and_same_turn_edit(tmp_path):
    with SandboxWorkspace(TASK) as box:
        c = controller(box, tmp_path, CloseoutConfig(coverage=True, requirements=ITEMS))
        await fix_quota(c)
        await tool(c, 2, "run_pytest", target=QUOTA)
        await c.after_tools(2)
        assert c.state.verified == 1 and c.state.gaps == ["expiry"]
        assert c.state.public is None and c.state.proactive_runs == 0
        await tool(c, 3, "run_pytest", target=QUOTA)
        await fix_expiry(c, 3)
        await c.after_tools(3)
        assert c.state.verified == 0 and c.state.coverage_runs == 1
        assert c.state.gaps == ["quota", "expiry"] and c.state.public is None
        await c.check_at_limit(3)
        assert c.state.final_public and c.state.verified == 2
        assert c.state.submissions == 0 and c.state.coverage_runs == 2


async def test_denial_or_missing_evidence_does_not_pass(tmp_path):
    with SandboxWorkspace(TASK) as box:
        c = controller(box, tmp_path, policy=DenyHighRiskPolicy())
        await c.check_at_limit(1)
        assert c.state.final_public is None and c.state.public_runs == 0
        denied, ran = await verify_requirements(box, ITEMS, 0, 1, c.policy, 5)
        assert not ran and denied["expiry"].reason == "permission_denied"
        item = Requirement(id="api", text="明确要求的节点缺失", tests=("tests/test_none.py::test_missing",))
        c = controller(box, tmp_path, CloseoutConfig(coverage=True, requirements=(item,)))
        await fix_quota(c)
        await fix_expiry(c)
        ver = await c.submit(4)
        assert c.state.final_public and not ver.passed and ver.reason == "requirement_failed"
        assert c.state.evidence["api"].reason == "missing_file"


async def test_real_checkpoint_keeps_version_and_evidence(tmp_path):
    path = tmp_path / "saved.json"
    with SandboxWorkspace(TASK) as first:
        c = controller(first, tmp_path)
        cp = Checkpoint(path, first, resume=False)
        with cp.lock:
            cp.start("修复窗口限流", c.config, [], [], None)
            await fix_quota(c)
            await c.cover(1)
            cursor = Cursor(messages=[], turns=[], reads=[], plan_only=0, ranges={}, redundant={},
                            rejections=0, failed_calls=set(), edited=True, failures=[], closeout=c.state)
            cp.save("修复窗口限流", "local", BudgetState(steps_used=1), cursor, None)
    with SandboxWorkspace(TASK) as second:
        cp = Checkpoint(path, second, resume=True)
        with cp.lock:
            with pytest.raises(ValueError, match="配置"):
                cp.start("修复窗口限流", AgentConfig(provider="ark", max_steps=10), [], [], None)
            saved = cp.start("修复窗口限流", c.config, [], [], None)
            restored = controller(second, tmp_path)
            restored.state = saved.cursor.closeout
            assert restored.state == c.state and restored.state.gaps == ["expiry"]
            await fix_expiry(restored)
            assert restored.state.revision == 2 and restored.state.verified == 0
            assert (await restored.submit(4)).passed and restored.state.verified == 2


async def test_first_edit_check_is_optional_and_once(tmp_path):
    opts = CloseoutConfig(coverage=True, early_coverage=True, requirements=ITEMS)
    with SandboxWorkspace(TASK) as box:
        c = controller(box, tmp_path, opts)
        await fix_quota(c)
        await c.after_tools(1)
        assert c.state.coverage_runs == 1 and c.state.gaps == ["expiry"] and c.state.phase == "repair"
        await tool(c, 2, "run_pytest", target=QUOTA)
        await c.after_tools(2)
        assert c.state.coverage_runs == 1
        await fix_expiry(c)
        await c.after_tools(3)
        assert c.state.coverage_runs == 1 and c.state.verified == 0
        assert (await c.submit(4)).passed and c.state.coverage_runs == 2


async def test_inverse_edits_are_not_progress(tmp_path):
    with SandboxWorkspace(TASK) as box:
        c = controller(box, tmp_path)
        await fix_quota(c)
        assert c.state.net_files == 1
        await tool(c, 2, "edit_file", path="src/limiter.py",
                   old_text="len(bucket) >= self.max_requests", new_text="len(bucket) > self.max_requests")
        assert c.state.net_files == 0 and c.state.phase == "focus"
        assert "内容相同" in await c.after_tools(2)
        assert c.state.revision == 2 and c.state.hint_count == 0


def test_archived_protocol_rejects_empty_real_answers_before_pytest(tmp_path):
    from agent_harness.loop.llm import LLMResponse
    from scripts.closeout_study import fingerprint
    path = TASK.parents[1] / "benchmarks_real/results/20261215-closeout/qwen.json"
    data = json.loads(path.read_text(encoding="utf8"))
    assert data["empty"]
    with SandboxWorkspace(TASK) as box:
        c = controller(box, tmp_path)
        budget = BudgetState()
        for step, sample in enumerate(data["empty"], 1):
            assert fingerprint(sample["response"]) == sample["digest"]
            reply = LLMResponse.model_validate(sample["response"])
            assert c.invalid_answer(step, reply, budget) is not None
        assert c.state.invalid_answers == len(data["empty"])
        assert c.state.submissions == c.state.public_runs == c.state.rejected == 0
        assert budget.consecutive_validation_errors == len(data["empty"])
        assert all(e.event_type == "invalid_submission" for e in read_trace(c.trace.path))


def test_audited_results_and_timing_alternatives():
    from scripts.closeout_routes import routes
    from scripts.closeout_study import CNY_CAP, TOKEN_CAP

    results = TASK.parents[1] / "benchmarks_real/results/20261215-closeout"
    saved = json.loads((results / "routes.json").read_text(encoding="utf8"))
    data = [json.loads((results / f"{model}.json").read_text(encoding="utf8")) for model in ("ark", "qwen")]
    assert saved == {d["design"]["provider"]: routes(d) for d in data}
    assert data[0]["design"]["runtime"] == data[1]["design"]["runtime"]
    assert data[0]["design"]["suite"] == data[1]["design"]["suite"]
    assert data[0]["metrics"]["overall"]["passed_without_delivery"] > 0
    assert data[1]["metrics"]["overall"]["premature_rate"] is None
    assert data[1]["metrics"]["overall"]["tokens_per_pass"] is None
    timing = saved["ark"]["coverage"]
    assert timing["observed"]["checks"] < timing["first"]["checks"] < timing["every"]["checks"]
    assert timing["first"]["with_actionable_failure"] == timing["every"]["with_actionable_failure"]
    assert sum(d["cost"]["tokens"] for d in data) <= TOKEN_CAP
    assert sum(d["cost"]["cny"] for d in data) <= CNY_CAP

    protocol = json.loads((results / "protocol.json").read_text(encoding="utf8"))
    replay = json.loads((results / "first-turn.json").read_text(encoding="utf8"))
    assert replay["initial"] == protocol["initial"] and replay["runtime"] == protocol["runtime"]
    assert replay["records"][0]["response_digest"] in {s["digest"] for s in data[1]["empty"]}
    assert replay["records"][0]["invalid"] == ["empty"]
    assert not replay["records"][0]["submission_checks"]
    assert replay["records"][1]["executed"] and not replay["records"][1]["invalid"]
    for metric, cap in (("tokens", TOKEN_CAP), ("cny", CNY_CAP)):
        assert sum(d["cost"][metric] for d in data) + protocol["cost"][metric] <= cap


@pytest.mark.parametrize("provider", ["ark", "qwen"])
def test_render_actual_trial_metrics(provider):
    from agent_harness.evals.runner import EvalReport, TrialResult, render_markdown_report, summarize_variant

    results = TASK.parents[1] / "benchmarks_real/results/20261215-closeout"
    data = json.loads((results / f"{provider}.json").read_text(encoding="utf8"))
    trials = [TrialResult.model_validate(r["trial"]) for r in data["entries"]]
    groups = [summarize_variant(name, True, [t for t in trials if t.variant == name])
              for name in data["design"]["arms"]]
    report = EvalReport(eval_id=trials[0].eval_id, provider=data["design"]["provider"],
                        model=data["design"]["model"], task_ids=data["design"]["tasks"], repeats=1,
                        trials=trials, variants=groups, output_dir=str(results))
    rendered = render_markdown_report(report)
    assert "正常结束后隐藏测试失败" in rendered and "独立公开与需求检查" in rendered
    assert ("无可判定样本" if provider == "qwen" else "通过但未正常结束 1 次") in rendered
    for group in groups:
        saved = data["metrics"]["groups"][group.variant]
        assert group.closeout == {k: saved[k] for k in group.closeout}
