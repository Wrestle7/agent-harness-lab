"""只使用已导出实测数据。测试不发模型请求，不加载本地 .env。"""
from collections import Counter
import re

import pytest

from scripts.decision_report import OUT, check_environment, check_paid, read, verify
from scripts.probe_environment import CONCURRENT
from scripts.stop_study import choose, score


def test_decision_totals_and_issue_sensitivity():
    data = verify()
    assert data["usage"] == dict(tokens=1841792, estimated_cny=0.69069346,
                                 with_holds=2105984, estimated_with_holds=0.87992866)
    assert data["sensitivity"]["progress"]["leave_one_out"] == [8, 11]
    assert data["sensitivity"]["holdout"]["by_task"]["task_real_17"] == 3
    assert data["sensitivity"]["holdout"]["leave_one_out"] == [0, 3]
    assert data["sensitivity"]["retention"]["leave_one_out"] == [0, 2]
    before, after = data["historical"], data["current"]
    assert (before["every_edit"]["checks"], before["every_edit"]["losses"]) == (74, 3)
    assert (after["any_green"]["losses"], after["any_green"]["public_false"]) == (1, 2)
    assert (after["check_green"]["checks"], after["check_green"]["after"]) == (4, 3)


def test_cutting_off_after_first_public_green_loses_real_requirements():
    cases = read(OUT / "stopping.json")["trials"]
    losses = {(r["task"], r["variant"], r["first_public"], r["first_pass"])
              for r in cases if r["passed"] and not score(r, "every_edit")["after"]}
    assert losses == {("task_real_01", "off", 9, 10), ("task_real_01", "retained", 10, 12),
                      ("task_real_11", "retained", 19, 20)}
    assert sum(len(r["checkpoints"]) for r in cases) == 90
    assert sum(r["tail_tokens"] or 0 for r in cases) == 2517321


def test_local_test_does_not_substitute_for_acceptance():
    data = read(OUT / "audit.json")
    trial = next(t for t in data["trials"] if t["variant"] == "ark-reminder-off")
    public = {p["step"]: p["public"] for p in trial["checkpoints"]}
    assert choose("any_green", trial["sequence"], public) == (6, 7, 0)
    assert choose("check_green", trial["sequence"], public) == (None, None, 1)
    assert trial["stable_pass"] == 25 and trial["passed"] and not trial["completed"]
    compact = next(t for t in data["trials"] if t["variant"] == "ark-compact")
    assert compact["edit_steps"] == [10, 25] and not compact["patch"]
    assert not compact["public"] and compact["hidden"] is None


def test_budget_does_not_double_count_reused_responses_or_drop_unknown_cost():
    data = read(OUT / "audit.json")
    assert sum(t["reused"] for t in data["recoveries"]) == 36
    assert sum(t["reused_tokens"] for t in data["recoveries"]) == 265676
    assert sum(t["recorded_previews"] for t in data["recoveries"]) == 7
    assert sum(t["steps"] for t in data["trials"]) == 229
    assert data["errors"] == {"HTTP 429": 3, "APITimeoutError": 1}
    data["holds"].clear()
    with pytest.raises(ValueError, match="错误次数"):
        check_paid(data)


def test_audit_rejects_duplicate_arm_or_edited_charge():
    data = read(OUT / "audit.json")
    data["trials"].append(data["trials"][0])
    with pytest.raises(ValueError, match="配对"):
        check_paid(data)
    data["trials"].pop()
    data["trials"][0]["step_usage"][0][-1] = 0
    with pytest.raises(ValueError, match="价格"):
        check_paid(data)


def test_only_designated_concurrent_test_varies_resource_limit():
    env, probe = read(OUT / "environment.json"), read(OUT / "audit.json")
    check_environment(env, probe)
    observations = Counter((c["pids"], c["verdict"]) for c in env["checks"] if c["target"] == CONCURRENT)
    assert observations == {(64, "thread_limit"): 3, (128, "passed"): 3}
    assert sum(c["counts"].get("passed") == 5406 for c in env["checks"]) == 2
    env["checks"].pop()
    with pytest.raises(ValueError, match="缺项"):
        check_environment(env, probe)


def test_user_visible_behavior_changes_after_first_green():
    records = read(OUT / "diagnosis.json")["trials"]
    outcomes = {(r["task"], r["variant"], r["step"]): r["results"] for r in records}
    for key, arm, first, last, already, absent in (
        ("01", "retained", 10, 12, "equal", "hash"),
        ("01", "off", 9, 10, "equal", "hash"),
        ("06", "ark-smoke", 12, 13, "domain", "message"),
        ("11", "retained", 19, 20, "override", "next_call"),
    ):
        early = outcomes["task_real_" + key, arm, first]
        assert early[f"test_{key}_{already}"] and not early[f"test_{key}_{absent}"]
        assert all(outcomes["task_real_" + key, arm, last].values())
    assert not outcomes["task_real_17", "siliconflow-reminder-on", 23]["test_17_alias"]
    assert outcomes["task_real_17", "ark-reminder-off", 25]["test_17_alias"]


def test_effect_is_counted_by_actual_exposure_not_just_the_switch():
    rows = {t["variant"]: t for t in read(OUT / "audit.json")["trials"]}
    assert rows["ark-reminder-on"]["reminder_steps"] == rows["ark-reminder-off"]["reminder_steps"] == []
    assert rows["siliconflow-reminder-on"]["reminder_steps"] == [13]
    assert rows["siliconflow-reminder-on"]["first_edit"] == 16
    assert not rows["siliconflow-reminder-on"]["passed"]
    assert len(rows["siliconflow-compact"]["masked_at"]) == 10
    assert not rows["siliconflow-retain"]["masked_at"]
    assert rows["siliconflow-retain"]["stop"] == rows["siliconflow-compact"]["stop"] == "loop_detected"


def test_deactivated_lesson_and_changed_outcome_are_on_different_tasks():
    data = read(OUT / "support.json")
    tasks = data["lessons"]["tasks"]
    assert [k for k, v in tasks.items() if v["active"] != v["retired"]] == ["task_real_10"]
    trials = data["memory_lifecycle"]["trials"]
    changed = {r["task"] for r in trials if r["variant"] == "active" and
               any(q["variant"] == "retired" and q["task"] == r["task"] and q["passed"] != r["passed"]
                   for q in trials)}
    assert changed == {"task_real_20"}


def test_export_contains_no_raw_prompt_credentials_or_machine_paths():
    for path in OUT.glob("*.json"):
        raw = path.read_text(encoding="utf8")
        assert not re.search(r'(?i)"(arguments_raw|content_preview|prompt_text|api_key|task_prompt|'
                             r'trace_path|patch_path|output_preview|authorization)"\s*:|'
                             r'(?i:[a-z]:[/\\]|sk-[a-z0-9]{12,}|bearer\s+[\w.-]{15,})', raw), path.name
