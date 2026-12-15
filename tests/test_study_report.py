import json
from pathlib import Path

import pytest

from agent_harness.schemas import TraceEvent
from scripts.study import schedule
from scripts.retrieval_eval import score_rankings
from scripts.study_report import client_totals, paired, safe_event, verify_export
from scripts.trace_review import published_lessons


def test_redacted_events_only_keep_whitelisted_fields():
    secret = "PRIVATE_TEST_MARKER"
    def render(kind, payload):
        event = TraceEvent(run_id=secret, step=5, event_type=kind, payload=payload)
        return safe_event(event)
    assert render("tool_result", dict(name=secret, ok=False, content=secret)) == {
        "event": "tool_result", "step": 5, "tool": "other", "ok": False}
    assert render("tool_call", dict(arguments_raw=secret)) is None
    assert render("llm_response", dict(content_preview=secret, tool_names=[secret],
                                       usage={"total_tokens": 101})) == {
        "event": "llm_response", "step": 5, "tokens": 101, "tool_calls": 1}
    assert secret not in json.dumps(render("run_started", dict(task=secret, model=secret)))


def test_study_schedule_interleaving_and_paired_counts():
    variants = ["off", "on"]
    jobs = list(schedule(["a", "b"], variants, 2, 123))
    assert jobs == list(schedule(["a", "b"], variants, 2, 123))
    assert len(jobs) == len(set(jobs)) == 8
    for left, right in zip(jobs[::2], jobs[1::2]):
        assert left[0] == right[0] and left[1] != right[1] and left[2] == right[2]
    rows = [dict(variant=arm, task=task, repeat=index, tokens=10,
                 passed=task == "a" if arm == "on" else index == 2)
            for task, arm, index in reversed(jobs)]
    result = paired(rows, variants)["on"]
    assert (result["wins"], result["losses"], result["ties"]) == (1, 1, 2)
    with pytest.raises(ValueError, match="配对"):
        paired(rows[:-1], variants)


def test_duplicate_trials_fail_offline_audit(tmp_path):
    record = dict(study="fold", variant="preview", task="task_09", repeat=2)
    (tmp_path / "studies.json").write_text('{"fold": {}}', encoding="utf8")
    (tmp_path / "trials.json").write_text(json.dumps([record, record]), encoding="utf8")
    with pytest.raises(ValueError, match="重复"):
        verify_export(tmp_path)


def test_public_memory_identifies_sources_and_retired_lessons():
    directory = Path(__file__).resolve().parents[1] / "benchmarks_real"
    lessons, sources = published_lessons(directory, {"sdist-content-check"})
    assert set(sources.values()) == {"task_real_05", "task_real_13", "task_real_15"}
    assert lessons["sdist-content-check"].status.value == "deprecated"
    assert len(lessons) == 3
    with pytest.raises(ValueError):
        published_lessons(directory, {"not-a-reviewed-entry"})


def test_upstream_sources_and_paired_acceptance():
    directory = Path(__file__).resolve().parents[1] / "benchmarks_real"
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf8"))
    assert len(manifest) == len({r["id"] for r in manifest}) == 20
    assert sum("issue" in row["origin"] for row in manifest) == 10
    sources = (directory / "SOURCES.md").read_text(encoding="utf8")
    for row in manifest:
        origin = row["origin"]
        assert row["commit"] in sources
        assert "issue" in origin or "pr" in origin
        if "issue" in origin:
            assert f"/issues/{origin['issue']})" in sources
        for name in ("test_public.py", "test_hidden.py"):
            file = directory / "checks" / row["id"][-2:] / name
            compile(file.read_bytes(), name, "exec")


RELEASE = Path(__file__).resolve().parents[1] / "benchmarks_real" / "results" / "20261214"


def published(filename):
    return json.loads((RELEASE / filename).read_text(encoding="utf8"))


def test_release_recalculates_and_uses_only_paired_trials():
    verify_export(RELEASE)
    batches = published("studies.json")
    assert len(batches) == 15
    assert sum(b["n"] for b in batches.values()) == 450
    assert sum(b["rechecked"] for b in batches.values()) == 372
    clients = published("clients.json")
    assert len(clients["tasks"]) == 7
    assert sum(c["replays"] for c in clients["totals"].values()) == 17
    del clients["tasks"]["task_real_02"]["kimicode"]
    with pytest.raises(ValueError, match="缺少同题"):
        client_totals(clients["tasks"])


def test_release_validated_inputs_and_retrieval_metrics():
    fixes = {x["id"]: x["commit"] for x in published("../../manifest.json")}
    validated = published("validation.json")
    assert len(validated) == len(fixes)
    assert {x["id"]: x["fix"] for x in validated} == fixes
    for case in validated:
        assert case["sandbox"] == "docker" and case["base"] != case["fix"]
        assert (case["regression"], case["target"], case["holdout"]) == (
            "pass", "fail_to_pass", "public_and_hidden_passed")
    gold = {case["id"]: set(case["changed"]) for case in validated}
    retrieval = published("retrieval.json")
    assert score_rankings(retrieval["rankings"], gold) == retrieval["metrics"]
    retrieval["rankings"]["task_real_01"]["lexical"] = ["same", "same"]
    with pytest.raises(ValueError, match="候选列表"):
        score_rankings(retrieval["rankings"], gold)


def test_release_recovery_and_trace_allowlist():
    before, after, final = published("resume.json")
    assert (before["phase"], after["phase"], final["phase"]) == ("pending", "ready", "finished")
    assert before["step"] == after["step"] < final["step"]
    assert 0 < before["tokens"] == after["tokens"] < final["tokens"]
    assert final["recovered_responses"] == 1 and final["added_test_passed"] and final["command_ok"]
    assert final["verifier"] == "public_and_hidden_passed"
    sample = published("trace.sample.json")
    assert sample[0]["event"] == "run_started" and sample[-1]["event"] == "run_finished"
    keys = {"step", "event", "tokens", "tool_calls", "masked", "tool", "ok"}
    assert all(set(event) <= keys for event in sample)
    trial = next(t for t in published("trials.json")
                 if (t["study"], t["variant"], t["task"], t["repeat"]) ==
                 ("fold", "preview", "task_09_kv_transaction", 2))
    assert sum(event.get("tokens", 0) for event in sample) == trial["tokens"]
    assert sample[-1]["step"] == trial["steps"]
