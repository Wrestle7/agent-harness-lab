"""对实际编辑前缀逐一验收。只读试次、Trace 和调用账本，不导入凭据，不请求模型。"""
import argparse
import asyncio
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from agent_harness.config import AgentConfig
from agent_harness.evals.runner import TrialResult, load_benchmark_tasks, run_hidden_tests_holdout
from agent_harness.loop import PytestCompletionVerifier, make_no_test_edit_guard
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.trace import read_trace
from scripts.paid_probe import ARMS, MAX_INPUT, MAX_OUTPUT, PROVIDERS, check_budget, manifest, report, rows
from scripts.probe_recovery import evidence
from scripts.study_report import require, write_json


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def successful_edits(events):
    """同一轮可能有多个工具，按工具结果顺序回放。只允许成功的 edit_file。"""
    edits, calls = [], {}
    for e in events:
        if e.event_type == "tool_call":
            call = ToolCall.model_validate(e.payload)
            key = (e.step, call.id)
            require(key not in calls, "同一步出现了重复调用标识")
            calls[key] = call
        if e.event_type == "tool_result" and e.payload["ok"]:
            key = (e.step, e.payload["tool_call_id"])
            require(key in calls and calls[key].name == e.payload["name"], "工具响应错位")
            require(calls[key].name not in {"create_file", "run_command"}, "仅支持固定评测工具")
            if calls[key].name == "edit_file":
                edits.append((e.step, calls[key]))
    return edits


def verify_files(run, trial, changes):
    net = {p: {"before": digest(a), "after": digest(b)}
           for p, (a, b) in changes.items() if a != b}
    if not trial.patch_path:
        require(not net, "试次未导出非空改动")
        return
    patch = run / "traces/patches" / (trial.run_id + ".patch")
    sidecar = json.loads(Path(str(patch) + ".json").read_text(encoding="utf8"))
    require(sidecar["files"] == net and sidecar["sha256"] == digest(patch.read_bytes()),
            "按工具重建的文件与最终补丁清单不同")


async def apply_edits(box, prefix, variant):
    registry = create_builtin_registry(box, edit_feedback="preview")
    policy = AutoApprovePolicy(write_guard=make_no_test_edit_guard(box))
    for step, call in prefix:
        require(call.name == "edit_file", "仅回放源文件编辑")
        result = await registry.execute(call, permission_policy=policy, step=step, timeout_sec=30)
        require(result.ok, f"{variant} 第 {step} 步无法重放")


async def check_prefix(run, trial, task, prefix, final):
    # 每个前缀从基线重新开始。隐藏测试的注入与执行副作用都不会进入下一个前缀。
    with SandboxWorkspace(task.repo_path, mode="docker") as box:
        require(not (box.root / "hidden_tests").exists(), "基线含隐藏测试")
        verifier = PytestCompletionVerifier(box, timeout_sec=60)
        await apply_edits(box, prefix, trial.variant)
        if final:
            verify_files(run, trial, box.changes)
        public = await verifier.verify()
        require(public.reason in {"pytest_passed", "pytest_failed", "pytest_error"}
                and not public.tampered_files, "隔离验收异常")
        hidden, reason = None, public.reason
        if public.passed:
            hidden, reason = await run_hidden_tests_holdout(
                task.repo_path, box.root, sandbox=box, timeout_sec=60)
            require(reason in {"public_and_hidden_passed", "hidden_tests_failed"},
                    f"隐藏验收异常 {reason}")
        if final:
            require((public.passed, hidden, reason) ==
                    (trial.public_passed, trial.hidden_passed, trial.verifier_reason),
                    f"{trial.variant} 最终结论与初次不符")
        return dict(step=prefix[-1][0], edits=len(prefix), public=public.passed, hidden=hidden, reason=reason)


async def rebuild(run, trial, task, events):
    edits = successful_edits(events)
    require(not trial.patch_path or edits, "补丁缺少成功编辑")
    checkpoints = []
    for i in range(1, len(edits) + 1):
        if i < len(edits) and edits[i][0] == edits[i-1][0]:
            continue
        checkpoints.append(await check_prefix(run, trial, task, edits[:i], i == len(edits)))
    return [s for s, _ in edits], checkpoints


def tail_metrics(events, checkpoints):
    """计算事后可见的用量上界。不能把隐藏测试当作在线停止信号。"""
    usage = {e.step: e.payload["usage"] for e in events if e.event_type == "llm_response"}
    first_public = next((p["step"] for p in checkpoints if p["public"]), None)
    first_pass = next((p["step"] for p in checkpoints if p["hidden"] is True), None)
    stable = None
    for p in reversed(checkpoints):
        if p["hidden"] is not True:
            break
        stable = p["step"]
    tail = None if stable is None else [u for i, u in usage.items() if i > stable]
    return dict(first_public=first_public, first_pass=first_pass, stable_pass=stable,
                tail_tokens=None if tail is None else sum(u["total_tokens"] for u in tail),
                tail_cny=None if tail is None or any(u.get("cost_cny") is None for u in usage.values())
                else round(sum(u["cost_cny"] for u in tail), 8))


def behavior(events):
    requests = [(e.step, e.payload) for e in events if e.event_type == "tool_call"]
    output = {(e.step, e.payload["tool_call_id"]): e.payload for e in events if e.event_type == "tool_result"}
    sequence, pytest_rows = [], []
    for step, req in requests:
        res = output.get((step, req["id"]))
        if res is None:
            continue
        name = req["name"]
        sequence.append([step, name, "ok" if res["ok"] else res["error_type"]])
        if name == "run_pytest":
            try:
                args = json.loads(req["arguments_raw"])
            except json.JSONDecodeError:
                args = None
            if not isinstance(args, dict):
                continue
            default = args.get("target", ".") in (".", "./") and not args.get("keyword")
            # 只导出是否命中已核实的错误类别，不导出模型原文或报错正文。
            missing = bool(re.search(r"ModuleNotFoundError: No module named ['\"]pretend['\"]",
                                     res["content"]))
            pytest_rows.append(dict(step=step, default=default, exit=res.get("exit_code"),
                                    missing_pretend=missing, ok=res["ok"]))
    return dict(sequence=sequence, pytest=pytest_rows,
                verifier=[[e.step, e.payload["reason"]] for e in events if e.event_type == "verifier_check"],
                reminder_steps=[e.step for e in events if e.event_type == "progress_reminder"],
                masked_at=[e.step for e in events if e.event_type == "context_masked"],
                context_chars=[e.payload["context_chars"] for e in events if e.event_type == "llm_request"])


def recoveries(run, trials, records):
    reports = []
    failed = {t["run_id"]: t for t in rows(run / "errors.jsonl")}
    targets = {t.run_id: t for t in trials}
    for rec in rows(run / "recovered.jsonl"):
        source, target = rec["source"], rec["target"]
        require(source in failed and target in targets and Path(source).name == source
                and Path(target).name == target, "恢复记录来源或去向有误")
        prev = failed.pop(source)
        old = read_trace(run / "traces" / (source + ".jsonl"))
        new = read_trace(run / "traces" / (target + ".jsonl"))
        prefix = [e for e in old[:-2] if e.event_type != "llm_retry"]
        require(rec["variant"] == targets[target].variant == prev["variant"]
                and targets[target].task_id == prev["task_id"]
                and old[-2].event_type == "llm_error" and old[-1].event_type == "run_finished"
                and prefix[-1].event_type == "llm_request" and rec["events_checked"] == len(prefix)
                and evidence(prefix) == evidence(new[:len(prefix)]), "恢复轨迹前缀不符")
        reason = old[-2].payload["message"]
        require(reason in {"APITimeoutError", "HTTP 429"}, "未知中断原因")
        responses = [e for e in prefix if e.event_type == "llm_response"]
        outputs = [e.payload for e in prefix if e.event_type == "tool_result"]
        require(rec["reused"] == len(responses) == prefix[-1].step - 1
                and rec["reused_tokens"] == prev["total_tokens"] ==
                sum(e.payload["usage"]["total_tokens"] for e in responses)
                and rec["recorded_previews"] == sum(r.get("trace_truncated", False) for r in outputs)
                and all(r["ok"] and r["name"] in {"read_file", "grep", "list_files", "update_plan"}
                        for r in outputs), "恢复前缀出现文件改动或记账不符")
        reports.append(dict(**rec, reason=reason, original_seconds=prev["latency_sec"],
                            retries_before_break=sum(e.event_type == "llm_retry" for e in old)))
    require(not failed and sum(r["reason"] == "APITimeoutError" for r in reports) ==
            sum(r.get("error") == "APITimeoutError" for r in records), "中断未核清")
    return reports


def run_checks(run, trials, meta):
    expected = {f"{p}-{arm}": key for p in PROVIDERS for arm, (key, _) in ARMS.items()}
    require(len(trials) == len(expected) and {t.variant: t.task_id for t in trials} == expected,
            "实验缺组、重组或题号不符")
    require(not (run / "pending.json").exists(), "尚有未结算调用")
    records = rows(run / "calls.jsonl")
    require(all(c["variant"] in expected for c in records), "存在未归组的调用")
    require(sum(c["total_tokens"] for c in records) <= meta["max_tokens"]
            and sum(c["cost_cny"] for c in records) <= meta["max_cny"], "预算超限")
    configs = {p: AgentConfig(provider=p) for p in PROVIDERS}
    for i, c in enumerate(records):
        cfg = configs[c["variant"].split("-")[0]]
        reserve = check_budget(records[:i], cfg)
        if c.get("error") == "APITimeoutError":
            require((c["total_tokens"], c["cost_cny"]) == (MAX_INPUT + MAX_OUTPUT, reserve),
                    "超时请求未按完整窗口预留")
        elif c.get("error"):
            require(c["error"] == "HTTP 429" and not c["total_tokens"] and not c["cost_cny"],
                    "异常用量需单独核对")
        else:
            require(c["cost_cny"] == cfg.estimate_cost_cny(
                c["prompt_tokens"], c["completion_tokens"], c["cached_prompt_tokens"]), "计价不符")
    required_ids = {t.run_id for t in trials if t.patch_path}
    replays = [json.loads(p.read_text(encoding="utf8")) for p in run.glob("replay-*.json")]
    verdicts = {t.run_id: (t.public_passed, t.hidden_passed, t.verifier_reason) for t in trials}
    require(any(len(group) == len(required_ids) and {r["run_id"] for r in group} == required_ids
                and all(r["same"] and (r["public"], r["hidden"], r["reason"]) == verdicts[r["run_id"]]
                        for r in group) for group in replays), "缺少完整补丁回放")
    return records


async def audit_one(run, trial, task, meta, records):
    variant = trial.variant
    provider = variant.split("-")[0]
    require(Path(trial.run_id).name == trial.run_id, "轨迹路径无效")
    base = report(trial, meta, provider, run=run)
    require(base["served_models"] == [meta["models"][provider]], "返回的模型版本与请求不符")
    calls = [c for c in records if c["variant"] == variant]
    billed = [c for c in calls if "error" not in c]
    events = read_trace(run / "traces" / (trial.run_id + ".jsonl"))
    usages = [e.payload["usage"] for e in events if e.event_type == "llm_response"]
    require(len(billed) == len(usages) and all(all(c.get(k) == v for k, v in u.items())
                for c, u in zip(billed, usages, strict=True)), "账本与逐轮模型回执不符")
    edit_steps, checkpoints = await rebuild(run, trial, task, events)
    return dict(**base, **behavior(events), **tail_metrics(events, checkpoints),
                checkpoints=checkpoints, throttled=sum(c.get("error") == "HTTP 429" for c in calls),
                wait_sec=round(sum(c.get("wait_sec", 0) for c in billed), 3),
                step_tokens=[u["total_tokens"] for u in usages],
                step_usage=[[u["prompt_tokens"], u["completion_tokens"], u["cached_prompt_tokens"],
                             u["cost_cny"]] for u in usages],
                edit_steps=edit_steps)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run = args.run
    meta = json.loads((run / "probe.json").read_text(encoding="utf8"))
    tasks = {t.task_id: t for t in load_benchmark_tasks(args.suite) if t.task_id in meta["tasks"]}
    require(meta == manifest(args.suite, tasks), "代码或题面与原批次不一致")
    trials = [TrialResult.model_validate(t) for t in rows(run / "trials.jsonl")]
    records = run_checks(run, trials, meta)
    recovered = recoveries(run, trials, records)
    entries = []
    for t in trials:
        entry = await audit_one(run, t, tasks[t.task_id], meta, records)
        print(t.variant, t.passed, len(entry["checkpoints"]), entry["stable_pass"],
              entry["tail_tokens"], flush=True)
        entries.append(entry)
    payload = dict(code_sha256=meta["code_sha256"], tasks=meta["tasks"], arms=meta["arms"],
                   verification_sha256=meta["verification_sha256"],
                   max_tokens=meta["max_tokens"], max_cny=meta["max_cny"], max_output=meta["max_output"],
                   rechecked=sum(bool(t.patch_path) for t in trials),
                   models=meta["models"], trials=entries, recoveries=recovered,
                   holds=[{k: r[k] for k in ("variant", "total_tokens", "cost_cny", "error")}
                          for r in records if r.get("error") and r["total_tokens"]],
                   errors=dict(Counter(c["error"] for c in records if c.get("error"))))
    if args.output.exists():
        require(json.loads(args.output.read_text(encoding="utf8")) == payload, "与已有审计报告不符")
    else:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        write_json(args.output, payload)


if __name__ == "__main__":
    asyncio.run(main())
