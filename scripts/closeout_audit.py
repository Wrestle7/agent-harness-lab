"""逐步回放完整编辑轮，验证最终补丁，归档无需密钥的同题对照。"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from agent_harness.closeout import CloseoutConfig, CloseoutState
from agent_harness.evals.runner import TrialResult, closeout_metrics, run_hidden_tests_holdout
from agent_harness.loop import PytestCompletionVerifier
from agent_harness.loop.coverage import verify_requirements
from agent_harness.loop.llm import LLMResponse
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.sandbox.patch import inspect_patch
from agent_harness.tools import AutoApprovePolicy
from agent_harness.trace import read_trace
from scripts.closeout_suite import OUT, TASKS, load_tasks
from scripts.closeout_study import ARMS, CNY_CAP, TOKEN_CAP, fingerprint, spend
from scripts.paid_probe import rows
from scripts.probe_audit import apply_edits, behavior, successful_edits, tail_metrics, verify_files
from scripts.study_report import require, write_json


def check_requests(run, meta, trial, events):
    key = trial.run_id
    ledger = rows(run / "calls.jsonl")
    valid = [c for c in ledger if not c.get("error")]
    paid = {c["key"]: c for c in valid}
    require(len(valid) == len(paid), "同一输入重复计费")
    history = [r for r in rows(run / "requests.jsonl") if r["run"] == key]
    used = [e for e in events if e.event_type == "llm_response"]
    require(len(used) == len(history) == trial.steps_used, "请求步数不一致")
    require(sum(e.payload["usage"]["total_tokens"] for e in used) == trial.total_tokens,
            "用量与轨迹不符")
    actual = 0
    previous = ""
    chain = []
    for index, (r, e) in enumerate(zip(history, used), 1):
        call = paid[r["key"]]
        require(e.step == r["step"] == call["step"] == index and r["previous"] == call["previous"] == previous,
                "复用链中断")
        require(r["source"] == call["run"] and call["run"].endswith(f"-{trial.task_id}-t1"), "响应来源不符")
        raw = json.loads((run / "responses" / (r["key"] + ".json")).read_text(encoding="utf8"))
        require(fingerprint(raw) == call["digest"], "响应内容发生变化")
        resp = LLMResponse.model_validate(raw)
        usage = resp.usage.model_dump()
        require(resp.usage.served_model == meta["model"] and usage == e.payload["usage"]
                and all(call[k] == v for k, v in usage.items()), "响应或用量记录不符")
        require([tc.name for tc in resp.tool_calls] == e.payload["tool_names"], "工具调用与响应不符")
        if call["run"] == key:
            actual += resp.usage.total_tokens
        previous = r["key"]
        chain.append(previous)
    return actual, chain


def audit_trace(run, meta, trial, task, *, arms=ARMS):
    events = read_trace(run / "traces" / (trial.run_id + ".jsonl"))
    first = [e.payload for e in events if e.event_type == "run_started"]
    last = [e.payload for e in events if e.event_type == "run_finished"]
    require(len(first) == len(last) == 1 and not trial.error and not trial.patch_error, "运行边界有误")
    start, end = first[0], last[0]
    settings = meta["settings"]
    expected = arms[trial.variant]
    if expected.coverage:
        expected = expected.model_copy(update={"requirements": task.requirements})
    require(start["provider"] == meta["provider"] and start["model"] == meta["model"]
            and start["task"] == task.prompt and CloseoutConfig.model_validate(start["closeout"]) == expected
            and start["mode"] == "eval" and not start["memory_enabled"] and start["plan_enabled"]
            and all(start[k] == settings[k] for k in ("max_steps", "max_cost_usd", "progress_reminder",
                                                      "max_tool_output_chars", "enable_observation_masking")),
            "实验配置或题面不一致")
    require(end["stop_reason"] == trial.stop_reason and end["budget"]["total_tokens"] == trial.total_tokens
            and trial.steps_used <= settings["max_steps"]
            and not any(e.event_type in {"run_resumed", "response_recovered", "llm_error"} for e in events),
            "终态或预算不符")
    state = trial.closeout
    require(state is not None and state.final_public == trial.public_passed, "缺失公开终态")
    observed = CloseoutState.model_validate(end["closeout"]).model_dump(mode="json")
    for k, v in state.model_dump(mode="json").items():
        # 基线在非正常退出时，外层评测器才进行一次终检。
        if end["closeout"]["final_public"] is None and k in {
            "final_public", "final_reason", "public_runs", "verifier_ms", "tampered_files"
        }:
            continue
        require(observed[k] == v, f"终态不符 {k}")
    counts = Counter(e.event_type for e in events)
    require(state.revision == counts["revision_changed"] and state.board_count == counts["coverage_board"]
            and state.budget_count == counts["budget_hint"] and state.hint_count == counts["completion_hint"]
            and all(v.revision == state.revision for v in state.evidence.values()), "版本或提示计数不符")
    require(trial.stop_reason != "completed" or (state.final_public and not state.gaps and state.submissions),
            "正常交付缺少必要证据")
    actual, chain = check_requests(run, meta, trial, events)
    return events, actual, chain


async def evaluate_version(box, task, verifier, rev, step):
    # 运行时已经结束。所有组在这里接受完全一致的额外公开测试，并与独立隐藏终审分列。
    public = await verifier.verify()
    require(public.reason in {"pytest_passed", "pytest_failed", "pytest_error"} and not public.tampered_files,
            f"公开验收异常 {public.reason}")
    ev, ran = await verify_requirements(box, task.requirements, rev, step, AutoApprovePolicy(), 60)
    require(ran and not verifier.snapshot.detect_tampering(box), "需求验收异常")
    statuses = {k: e.status for k, e in ev.items() if e.tests}
    require(all(e.reason not in {"invalid_report", "timeout", "permission_denied", "test_tampered"}
                for e in ev.values()), "不可判定的额外公开验收")
    hidden, reason = None, public.reason
    if public.passed:
        hidden, reason = await run_hidden_tests_holdout(task.repo_path, box.root, sandbox=box, timeout_sec=60)
        require(reason in {"public_and_hidden_passed", "hidden_tests_failed"}, "隐藏验收异常")
    syntax = public.reason == "pytest_error" and any(
        exc in public.output for exc in ("SyntaxError:", "IndentationError:", "TabError:"))
    return dict(public=public.passed, hidden=hidden, reason=reason, syntax_error=syntax, checks=statuses)


def check_final(trial, point):
    require((point["public"], point["hidden"], point["reason"]) ==
            (trial.public_passed, trial.hidden_passed, trial.verifier_reason), "最终结论与原始试次不符")
    require(trial.passed == (point["hidden"] is True), "最终通过标记不符")
    if trial.closeout.checked:
        require({k: ev.status for k, ev in trial.closeout.evidence.items() if ev.tests} == point["checks"],
                "最终需求证据与重建不符")


async def replay_edits(run, task, trial, events, memo):
    edits = successful_edits(events)
    require(len(edits) == trial.closeout.revision, "成功编辑次数与版本不一致")
    points = []
    # 每个独特的完整工具轮从未注入隐藏测试的干净副本开始。相同编辑序列只验证一次。
    ends = [n for n in range(1, len(edits) + 1) if n == len(edits) or edits[n-1][0] != edits[n][0]] or [0]
    for n in ends:
        step = edits[n-1][0] if n else 0
        key = fingerprint([task.task_id, [call.arguments_raw for _, call in edits[:n]]])
        if key not in memo:
            with SandboxWorkspace(task.repo_path, mode="docker") as box:
                require(not (box.root / "hidden_tests").exists(), "隔离失败")
                verifier = PytestCompletionVerifier(box, timeout_sec=60)
                await apply_edits(box, edits[:n], trial.variant)
                result = await evaluate_version(box, task, verifier, n, step)
                memo[key] = result, dict(box.changes)
        result, changes = memo[key]
        # 操作路径可不同，去重与是否交付以最终文件字节为准，改回原文记为零净改动。
        files = [(name, sha256(after).hexdigest()) for name, (before, after) in sorted(changes.items())
                 if before != after]
        points.append(dict(step=step, edits=n, net_files=len(files),
                           version_key=fingerprint([task.task_id, files]), **result))
        if n == len(edits):
            verify_files(run, trial, changes)
            check_final(trial, result)
    if trial.patch_path:
        # 另走一次补丁路径，避免把“工具序列可重放”误当作“导出的 patch 可以独立交付”。
        with SandboxWorkspace(task.repo_path, mode="docker") as box:
            verifier = PytestCompletionVerifier(box, timeout_sec=60)
            inspect_patch(box.root, (run / "traces/patches" / (trial.run_id + ".patch")).resolve(), write=True)
            public = await verifier.verify()
            hidden, reason = None, public.reason
            if public.passed:
                hidden, reason = await run_hidden_tests_holdout(task.repo_path, box.root, sandbox=box, timeout_sec=60)
            require((public.passed, hidden, reason) == (trial.public_passed, trial.hidden_passed, trial.verifier_reason),
                    "补丁复验与工具重建不一致")
    return points

def derive(points, per_step):
    """离线定义。只在完整工具轮结束后判定，修复后的提交和验证也在尾段内。"""
    first = next((p["step"] for p in points if p["hidden"] is True), None)
    stable = None
    for item in reversed(points):
        if item["hidden"] is not True:
            break
        stable = item["step"]
    green = next((p for p in points if p["public"]), None)
    return dict(
        first_public=green["step"] if green else None, first_pass=first, stable_pass=stable,
        tail_tokens=sum(per_step[stable:]) if stable is not None else None,
        tail_steps=len(per_step) - stable if stable is not None else None,
        regressed=first is not None and any(p["step"] > first and p["hidden"] is not True for p in points),
        unsafe_first_public=bool(green and green["hidden"] is not True),
        incomplete_when_green=bool(green and "failed" in green["checks"].values()),
        all_mapped=all(v == "verified" for v in points[-1]["checks"].values()),
    )


def sanitized(trial, events, points, actual, chain):
    per_step = [e.payload["usage"]["total_tokens"] for e in events if e.event_type == "llm_response"]
    result = derive(points, per_step)
    existing = tail_metrics(events, points)
    require(all(result[k] == existing[k] for k in ("first_public", "first_pass", "stable_pass", "tail_tokens")),
            "尾段用量复核不符")
    # 所有项目均为枚举、数量、公开测试节点或请求指纹。无回答、日志正文或工作区路径。
    t = trial.model_dump(mode="json", exclude_unset=True,
                         exclude={"trace_path", "patch_path", "error", "patch_error", "latency_sec"})
    signals = {}
    for name in ("completion_hint", "review_feedback", "budget_hint", "coverage_board", "coverage_check"):
        signals[name] = [e.step for e in events if e.event_type == name]
    decisions = [[e.step, e.payload["phase"], e.payload["revision"]] for e in events
                 if e.event_type == "completion_decision"]
    empty = [e for e in events if e.event_type == "llm_response" and not e.payload["tool_call_count"]
             and not e.payload["content_preview"]]
    empty_steps = [e.step for e in empty]
    wasted_ms = sum(e.payload["duration_ms"] for e in events if e.event_type == "public_check"
                    and e.payload["purpose"] == "submission" and e.step in empty_steps)
    return dict(trial=t, has_patch=bool(trial.patch_path), versions=points, steps=per_step, **result,
                signals=signals, new_tokens=actual, request_chain=chain, tools=behavior(events)["sequence"],
                empty_steps=empty_steps, empty_checks_ms=round(wasted_ms, 3),
                budget_phases=[[e.step, e.payload["phase"]] for e in events if e.event_type == "budget_hint"],
                decision_phases=decisions)


def rate(x, n):
    return round(x / n, 6) if n else None


def group_metrics(entries):
    trials = [TrialResult.model_validate(r["trial"]) for r in entries]
    metrics = closeout_metrics(trials)
    green = [r for r in entries if r["first_public"] is not None]
    ever = [r for r in entries if r["first_pass"] is not None]
    stable = [r for r in entries if r["stable_pass"] is not None]
    regressions = sum(r["regressed"] for r in ever)
    tails = sum(r["tail_tokens"] for r in stable)
    unsafe = sum(r["unsafe_first_public"] for r in green)
    hint_or_feedback = sum(bool(r["signals"]["completion_hint"] or r["signals"]["review_feedback"]) for r in entries)
    mapped = [v for r in entries for v in r["versions"][-1]["checks"].values()]
    return dict(**metrics, syntax_errors=sum(r["versions"][-1]["syntax_error"] for r in entries),
                empty_responses=sum(len(r["empty_steps"]) for r in entries),
                empty_checks_ms=round(sum(r["empty_checks_ms"] for r in entries), 3),
                no_edit=sum(not r["versions"][-1]["edits"] for r in entries),
                zero_diff=sum(r["versions"][-1]["edits"] > 0 and not r["has_patch"] for r in entries),
                posthoc_mapped=len(mapped), posthoc_verified=mapped.count("verified"),
                strict_pass=sum(r["all_mapped"] and r["trial"]["passed"] for r in entries),
                strict_delivery=sum(r["all_mapped"] and r["trial"]["passed"]
                                    and r["trial"]["stop_reason"] == "completed" for r in entries),
                ever_public=len(green), unsafe_first_public=unsafe, unsafe_first_public_rate=rate(unsafe, len(green)),
                ever_pass=len(ever), regressions=regressions, regression_rate=rate(regressions, len(ever)),
                stable=len(stable), tail_tokens=tails if stable else None,
                tail_fraction=rate(tails, sum(r["trial"]["total_tokens"] for r in stable)),
                tail_steps=sum(r["tail_steps"] for r in stable) if stable else None,
                hints_or_negative_feedback=hint_or_feedback,
                actual_coverage=sum(bool(r["trial"]["closeout"]["coverage_runs"]) for r in entries),
                patches=sum(r["has_patch"] for r in entries), new_tokens=sum(r["new_tokens"] for r in entries))


def compare(entries, pairs):
    index = {(r["trial"]["task_id"], r["trial"]["variant"]): r for r in entries}
    changes = []
    for task_id in TASKS:
        for base, treatment in pairs:
            x = index.get((task_id, base))
            y = index.get((task_id, treatment))
            if x is None or y is None:
                continue
            same = 0
            for before, after in zip(x["request_chain"], y["request_chain"]):
                if before != after:
                    break
                same += 1
            a, b = x["trial"], y["trial"]
            changes.append(dict(task=task_id, base=base, treatment=treatment, shared_steps=same,
                                equal_requests=same == a["steps_used"] == b["steps_used"],
                                token_delta=b["total_tokens"] - a["total_tokens"],
                                pass_delta=int(b["passed"]) - int(a["passed"]),
                                delivery_delta=int(b["passed"] and b["stop_reason"] == "completed")
                                - int(a["passed"] and a["stop_reason"] == "completed")))
    return changes


def summarize(entries):
    pairs = [("baseline", a) for a in "ABCDE"] + [("A", "D"), ("B", "D"), ("D", "E")]
    groups = {a: group_metrics([r for r in entries if r["trial"]["variant"] == a]) for a in ARMS
              if any(r["trial"]["variant"] == a for r in entries)}
    # 不同请求和编辑序列仍可能生成相同代码，按题目和最终文件指纹去重。
    unique = {p["version_key"]: p for r in entries for p in r["versions"] if p["edits"]}
    positive = [p for p in unique.values() if p["public"]]
    negative = [p for p in unique.values() if not p["public"]]
    return dict(overall=group_metrics(entries), groups=groups, pairs=compare(entries, pairs),
                unique_versions=dict(total=len(unique), public_pass=len(positive),
                                     hidden_fail=sum(p["hidden"] is False for p in positive),
                                     detected_by_mapping=sum(p["hidden"] is False and "failed" in p["checks"].values()
                                                             for p in positive),
                                     false_rejection=sum(p["hidden"] is True and "failed" in p["checks"].values()
                                                         for p in positive),
                                     public_fail=len(negative),
                                     mixed_on_public_failure=sum({"verified", "failed"} <= set(p["checks"].values())
                                                                 for p in negative)))


def verify_export(data):
    meta = data["design"]
    entries = data["entries"]
    empty_keys = [r["request_chain"][step - 1] for r in entries for step in r["empty_steps"]]
    require([v["key"] for v in data["empty"]] == empty_keys, "空响应样本错位")
    for rec in data["empty"]:
        obj = LLMResponse.model_validate(rec["response"])
        require(not obj.content and not obj.tool_calls and obj.usage.served_model == meta["model"]
                and fingerprint(rec["response"]) == rec["digest"], "空响应样本核验异常")
    require([[r["trial"]["task_id"], r["trial"]["variant"]] for r in entries] == meta["schedule"],
            "未形成预定的完整对照")
    require(data["metrics"] == summarize(entries), "归档指标不一致")
    require(len({r["trial"]["run_id"] for r in entries}) == len(entries), "试次编号重复")
    require(data["cost"]["tokens"] <= TOKEN_CAP and data["cost"]["cny"] <= CNY_CAP, "超出实验预算")
    require(data["cost"]["tokens"] >= sum(r["new_tokens"] for r in entries), "付费总量少于实际调用")
    for r in entries:
        trial = TrialResult.model_validate(r["trial"])
        require(r["has_patch"] == bool(r["versions"][-1]["net_files"]), "补丁与净改动不符")
        require(len(r["steps"]) == len(r["request_chain"]) == trial.steps_used
                and trial.total_tokens == sum(r["steps"]), "归档步数或用量有误")
        require(all(r[k] == v for k, v in derive(r["versions"], r["steps"]).items()), "归档版本指标有误")
        check_final(trial, r["versions"][-1])


async def audit(run, suite, target):
    tasks = load_tasks(suite)
    meta = json.loads((run / "manifest.json").read_text(encoding="utf8"))
    require(meta["suite"] == json.loads((suite / "suite.json").read_text(encoding="utf8"))["sha256"],
            "底层题目变化")
    require(not (run / "pending.json").exists(), "仍有未结算请求")
    trials = [TrialResult.model_validate(r) for r in rows(run / "trials.jsonl")]
    require([[t.task_id, t.variant] for t in trials] == meta["schedule"], "实验未完整结束")
    entries, memo = [], {}
    for trial in trials:
        task = tasks[trial.task_id]
        events, actual, chain = audit_trace(run, meta, trial, task)
        points = await replay_edits(run, task, trial, events, memo)
        entries.append(sanitized(trial, events, points, actual, chain))
        print("checked", trial.task_id, trial.variant, trial.verifier_reason,
              "versions", len(points), "unique", len(memo), flush=True)
    # 只归档没有正文和工具的真实响应，作为协议回归输入，避免泄露任务内容。
    empty = []
    for r in entries:
        for step in r["empty_steps"]:
            key = r["request_chain"][step - 1]
            raw = json.loads((run / "responses" / (key + ".json")).read_text(encoding="utf8"))
            require(raw["content"] == "" and not raw["tool_calls"], "拒绝导出含正文或工具的响应")
            empty.append(dict(key=key, response=raw, digest=fingerprint(raw)))
    data = dict(design=meta, cost=spend(run), entries=entries, metrics=summarize(entries), empty=empty)
    verify_export(data)
    if not target.exists():
        write_json(target, data)
    require(json.loads(target.read_text(encoding="utf8")) == data, "已有导出与复算不一致")
    print("verified", target, sha256(target.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", type=Path, default=OUT)
    parser.add_argument("--run", type=Path, default=OUT)
    outputs = parser.add_mutually_exclusive_group(required=True)
    outputs.add_argument("--export", type=Path, help="验证原始轨迹和 Docker 补丁后导出")
    outputs.add_argument("--inspect", action="store_true", help="核对已结束试次的请求链和策略事件，无需 Docker")
    outputs.add_argument("--check", type=Path, nargs="+", help="只用脱敏文件重新计算，不需 Docker 或凭据")
    args = parser.parse_args()
    if args.inspect:
        meta = json.loads((args.run / "manifest.json").read_text(encoding="utf8"))
        tasks = load_tasks(args.suite)
        trials = [TrialResult.model_validate(r) for r in rows(args.run / "trials.jsonl")]
        for trial in trials:
            events, actual, _ = audit_trace(args.run, meta, trial, tasks[trial.task_id])
            steps = [e.step for e in events if e.event_type in {"review_feedback", "completion_hint", "budget_hint"}]
            print(trial.task_id, trial.variant, trial.stop_reason, trial.verifier_reason,
                  "new", actual, "logical", trial.total_tokens, "signals", steps)
        print(spend(args.run))
        return
    if args.export:
        asyncio.run(audit(args.run, args.suite, args.export))
        return
    total, cny = 0, 0
    designs = []
    for path in args.check:
        data = json.loads(path.read_text(encoding="utf8"))
        verify_export(data)
        designs.append(data["design"])
        total += data["cost"]["tokens"]
        cny += data["cost"]["cny"]
        print("verified", data["design"]["model"], len(data["entries"]), "trials")
    require(total <= TOKEN_CAP and cny <= CNY_CAP, "合计超出预算")
    require(all(all(d[k] == designs[0][k] for k in ("suite", "runtime", "settings", "tasks", "max_output"))
                for d in designs), "跨模型的运行配置或题集不一致")
    print("tokens", total, "CNY", round(cny, 8))


if __name__ == "__main__":
    main()
