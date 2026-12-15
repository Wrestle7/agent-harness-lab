"""中断的同题实验按完整配对分析。原始记录和严格全量报告保持不变。"""
import argparse
from collections import Counter
import hashlib
from itertools import combinations
import json
from pathlib import Path
import tempfile

from agent_harness.evals.runner import TrialResult
from agent_harness.trace import read_trace
from scripts.study_report import detail, paired, require, summarize, write_json


def bindings(run, trial, meta, gold):
    events = read_trace(run / "traces" / (trial.run_id + ".jsonl"))
    start = next(e.payload for e in events if e.event_type == "run_started")
    settings = {**meta["config"], **meta["arms"][trial.variant]}
    for key in ("retrieval", "retrieval_packages_only", "explore", "explore_evidence",
                "max_memory_lessons", "memory_tag_pairs", "enable_observation_masking",
                "retain_observation_chars", "skills", "match_skills", "max_steps", "max_cost_usd"):
        if key in settings and key in start:
            require(settings[key] == start[key], f"配置不一致 {trial.run_id} {key}")
    result = {}
    for event in events:
        p = event.payload
        if event.event_type == "memory_loaded":
            require(all(item["source_task"] != trial.task_id for item in p["lesson_matches"]), "来源题泄漏")
            require(not set(p["lesson_ids"]).intersection(p["inactive_ids"]), "已停用经验仍被注入")
            if meta["study"] == "memory_lifecycle":
                removed = meta["retired_lesson"]
                require((removed in p["inactive_ids"]) == (trial.variant == "retired"), "经验状态不符")
                require(trial.variant != "none" or not p["lesson_ids"], "空白对照发生了经验注入")
            result["lessons"] = p["lesson_ids"]
        if event.event_type == "explorer_finished" and p.get("evidence") is not None:
            info = p["evidence"]
            child = read_trace(run / "traces/exploration" / (p["child_run_id"] + ".jsonl"))
            successful = {e.payload["tool_call_id"]: e.payload["name"] for e in child
                          if e.event_type == "tool_result" and e.payload["ok"]}
            positions = {(e.payload["call_id"], key): location for e in child
                         if e.event_type == "explorer_sources"
                         for key, location in e.payload["locations"].items()}
            cites = info["cited"]
            for key, anchor in cites.items():
                cid = anchor["call_id"]
                first, last = anchor["first"], anchor["last"]
                loc = f"{anchor['path']}:{first}" + (f"-{last}" if first != last else "")
                require(successful.get(cid) == anchor["tool"] and anchor["tool"] in {"read_file", "grep"}
                        and 1 <= first <= last and positions.get((cid, key)) == loc, "引用未对应到成功读取")
            require(p["summary_chars"] <= 1200 and len(cites) <= 3, "交接摘要超限")
            require(info["verified_count"] == (0 if info["fallback"] else len(cites)), "引用数量不符")
            result["handoff"] = dict(count=info["verified_count"], fallback=info["fallback"],
                                     rejected=info["rejected"], locations=len(cites),
                                     reference_hit=any(s["path"] in gold[trial.task_id] for s in cites.values()))
    if settings.get("explore_evidence"):
        require("handoff" in result, "缺少探索交接记录")
    if meta["study"] == "memory_lifecycle":
        require("lessons" in result, "缺少经验记录")
    return result


def analyze(run: Path):
    meta = json.loads((run / "study.json").read_text(encoding="utf8"))
    truth = Path(meta["suite"]).parent / "verification.jsonl"
    require(hashlib.sha256(truth.read_bytes()).hexdigest() == meta["verification_sha256"], "题库版本不符")
    gold = {x["id"]: set(x["changed"]) for x in map(json.loads, truth.read_text(encoding="utf8").splitlines())}
    trials = [TrialResult.model_validate_json(line)
              for line in (run / "trials.jsonl").read_text(encoding="utf8").splitlines()]
    arms = list(meta["arms"])
    planned = {tuple(job) for job in meta["jobs"]}
    require(len(planned) == len(meta["jobs"]), "计划内有重复任务")
    rows = {(t.task_id, t.variant, t.trial_index): t for t in trials}
    require(len(trials) == len(rows) == len({t.run_id for t in trials}) and rows.keys() <= planned,
            "重复或混入其他批次")
    patches = {t.run_id: t for t in trials if t.patch_path}
    require(not any(t.patch_error or (t.passed and not t.patch_path) for t in trials), "补丁缺失或导出错误")
    checked, drift = set(), []
    for path in sorted(run.glob("replay-*.json")):
        for replay in json.loads(path.read_text(encoding="utf8")):
            source = patches[replay["run_id"]]
            require((source.public_passed, source.hidden_passed) == (replay["public"], replay["hidden"]),
                    "补丁回放的公开或隐藏测试结果不同，停止统计")
            checked.add(source.run_id)
            exact = source.verifier_reason == replay["reason"]
            require(exact == replay["same"], "复验标志不符")
            if not exact:
                drift.append(dict(task=source.task_id, variant=source.variant, repeat=source.trial_index,
                                  initial=source.verifier_reason, replayed=replay["reason"]))
    require(checked == patches.keys(), "存在未复验的补丁")
    valid = {}
    interrupted = []
    for key, trial in rows.items():
        if trial.error:
            interrupted.append(dict(task=trial.task_id, variant=trial.variant, repeat=trial.trial_index,
                                    reason="balance" if "insufficient_balance" in trial.error else "runtime"))
            continue
        valid[key] = {**detail(run, trial, meta), **bindings(run, trial, meta, gold)}
    matrix = sorted({(t, i) for t, _, i in planned})
    require(all((t, arm, i) in planned for t, i in matrix for arm in arms), "试验设计没有配对")
    remaining = [(t, i) for t, i in matrix if any((t, arm, i) not in valid for arm in arms)]
    complete = [valid[t, arm, i] for t, i in matrix if (t, i) not in remaining for arm in arms]
    require(complete, "没有完整的同题对照")
    exclusions = {(row["task"], row["repeat"]) for row in drift}
    exact = [row for row in complete if (row["task"], row["repeat"]) not in exclusions]
    scores = {arm: summarize([row for row in complete if row["variant"] == arm]) for arm in arms}
    contrasts = {f"{a}/{b}": paired(complete, [a, b])[b] for a, b in combinations(arms, 2)}
    return dict(study=meta["study"], planned=len(planned), attempted=len(rows), valid=len(valid),
                complete=len(complete), interrupted=interrupted, remaining_groups=remaining,
                unpaired=len(valid)-len(complete), rechecked=len(checked), drift=drift,
                observed_tokens=sum(t.total_tokens for t in trials),
                estimated_usd=round(sum(t.cost_usd for t in trials), 6),
                by_arm=scores, pairs=contrasts, trials=complete,
                strict_pairs={arm: dict(Counter("passed" if r["passed"] else "failed"
                                                 for r in exact if r["variant"] == arm)) for arm in arms})


def main():
    p = argparse.ArgumentParser(description="只使用完成配对的试次，逐一核查真实轨迹、交接证据和回放")
    p.add_argument("runs", type=Path, nargs="+")
    data = {}
    for run in p.parse_args().runs:
        report = analyze(run)
        label = report["study"]
        require(label not in data, "一次只对比每种实验的一批")
        data[label] = report
        print(label, report["complete"], "/", report["planned"], "实际派发", report["attempted"])
        print("配对双测 / 正常交付", {a: (d["passed"], d["completed"]) for a, d in report["by_arm"].items()})
        print("复验", report["rechecked"], "原因变化", report["drift"])
    out = Path(tempfile.mkdtemp(dir="runs", prefix="effects-")) / "paired.json"
    write_json(out, data)
    print(out)


if __name__ == "__main__":
    main()
