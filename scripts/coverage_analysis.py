"""复核首次编辑检查实验。--export 只运行本地 Docker，--check 只读脱敏归档。"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
from math import comb
from pathlib import Path

from agent_harness.evals.runner import TrialResult
from scripts.closeout_audit import audit_trace, check_final, derive, group_metrics, replay_edits, sanitized
from scripts.closeout_study import COMMON_SETTINGS
from scripts.closeout_suite import load_tasks
from scripts import coverage_history as history, coverage_qwen as qwen
from scripts.coverage_pair import (ARMS, CNY_CAP, MAX_OUTPUT, MODEL, OUT, PROVIDER, SETTINGS, TASKS,
                                   TOKEN_CAP, design, schedule, verify_config)
from scripts.paid_probe import rows
from scripts.probe_audit import behavior
from scripts.study_report import require, write_json


def checks(events):
    """仅保存节点状态，避免泄露模型文字、源码和运行目录。"""
    result = []
    for event in events:
        if event.event_type != "coverage_check":
            continue
        p = event.payload
        require(p["ran"] and all(v["revision"] == p["revision"] and v["step"] == event.step
                                 for v in p["evidence"].values()), "检查缺少当版证据")
        result.append(dict(step=event.step, edits=p["revision"], duration_ms=p["duration_ms"],
                           checks={k: v["status"] for k, v in p["evidence"].items() if v["tests"]}))
    return result


def outcome(entry):
    t = entry["trial"]
    return dict(passed=t["passed"], delivered=t["passed"] and t["stop_reason"] == "completed",
                mapped=entry["all_mapped"])


def compare_pair(b, early):
    """从第一轮写入和下一次模型输入判断是否真的收到了更早的反馈。"""
    first, last = b["versions"][0], b["versions"][-1]
    require(first == early["versions"][0], "首次提交给检查器的版本不同")
    edit = first["step"]
    shared = 0
    for left, right in zip(b["request_chain"], early["request_chain"]):
        if left != right:
            break
        shared += 1
    require(shared >= edit, "首次成功编辑前已分叉")
    triggered = early["trial"]["closeout"]["early_checked"]
    if edit and edit < len(early["steps"]):
        require(triggered, "已有后续请求却未触发首次编辑检查")
    if not edit:
        status = "no_edit"
    elif not triggered or edit == len(early["steps"]):
        status = "no_next_request"
    elif edit in b["signals"]["coverage_check"]:
        status = "both_checked"
    else:
        status = "earlier_feedback"
    if triggered:
        require(edit and early["timeline"][0]["step"] == edit, "首次检查时机异常")
    if status == "earlier_feedback":
        require(shared == edit < min(len(b["steps"]), len(early["steps"]))
                and edit + 1 in early["signals"]["coverage_board"], "下一请求未收到差异化证据")
    else:
        require(shared == len(b["steps"]) == len(early["steps"])
                and last == early["versions"][-1], "未受干预却出现分叉")
    return dict(task_id=b["trial"]["task_id"], first_edit=edit or None, shared_steps=shared,
                first_passed=first["hidden"] is True if edit else None,
                feedback=status, first_checks=first["checks"] if edit else None,
                shared_tokens=sum(b["steps"][:shared]),
                same_final=last["version_key"] == early["versions"][-1]["version_key"],
                B=outcome(b), early=outcome(early),
                delta_tokens=sum(early["steps"]) - sum(b["steps"]))


def paired_effect(pairs, key):
    # 双侧精确 McNemar 检验，条件是同题两个二元结局不一致。无不一致对时不报 p 值。
    wins = sum(p["early"][key] and not p["B"][key] for p in pairs)
    losses = sum(p["B"][key] and not p["early"][key] for p in pairs)
    both = sum(p["B"][key] and p["early"][key] for p in pairs)
    d, n = wins + losses, len(pairs)
    tail = sum(comb(d, i) for i in range(min(wins, losses) + 1))
    return dict(early_only=wins, B_only=losses, both=both, neither=n - d - both,
                delta_pp=round(100 * (wins - losses) / n, 4),
                exact_p=min(1, 2 * tail / 2**d) if d else None)


def summarize(entries):
    index = {(r["trial"]["task_id"], r["trial"]["variant"]): r for r in entries}
    tasks = sorted({key[0] for key in index})
    pairs = [compare_pair(index[t, "B"], index[t, "early"]) for t in tasks]
    groups = {}
    for arm in ARMS:
        group = [index[t, arm] for t in tasks]
        groups[arm] = dict(**group_metrics(group), steps=sum(len(e["steps"]) for e in group),
                           coverage_ms=round(sum(c["duration_ms"] for r in group for c in r["timeline"]), 3),
                           stop_reasons=dict(Counter(r["trial"]["stop_reason"] for r in group)))
    effects = {k: paired_effect(pairs, k) for k in ("passed", "delivered", "mapped")}
    return dict(groups=groups, effects=effects, pairs=pairs, feedback=dict(Counter(p["feedback"] for p in pairs)),
                shared_steps=sum(p["shared_steps"] for p in pairs), shared_tokens=sum(p["shared_tokens"] for p in pairs))


def verify_entry(r, tasks):
    t = TrialResult.model_validate(r["trial"])
    state = t.closeout
    points, timeline = r["versions"], r["timeline"]
    first, last = points[0], points[-1]
    require(len(r["steps"]) == len(r["request_chain"]) == t.steps_used <= SETTINGS["max_steps"]
            and t.total_tokens == sum(r["steps"]) == t.prompt_tokens + t.completion_tokens, "用量或步数不一致")
    require(state and not t.tampered_files and not t.error and not t.patch_error
            and r["has_patch"] == bool(last["net_files"]) and last["edits"] == state.revision
            and state.final_public == t.public_passed, "终态或交付物不一致")
    require(t.stop_reason != "completed" or (t.public_passed and state.submissions and not state.gaps),
            "交付缺少证据")
    require(r["signals"]["coverage_board"] == list(range(1, t.steps_used + 1)) and not state.budget_count
            and not state.hint_count and state.coverage_runs == len(timeline)
            and r["signals"]["coverage_check"] == [c["step"] for c in timeline], "检查或提示记录不一致")
    require(not state.early_checked or (t.variant == "early" and first["edits"] and timeline
                                        and timeline[0]["step"] == first["step"]), "首次编辑触发异常")
    expected_ids = {k for k, v in tasks[t.task_id]["reference"]["requirements"].items() if v == "verified"}
    require(all(p["checks"].keys() == expected_ids for p in points), "逐项证据缺失")
    require(all(a["step"] < b["step"] and a["edits"] < b["edits"] for a, b in zip(points, points[1:]))
            and last["step"] <= t.steps_used, "编辑轮次不一致")
    require(len({c["edits"] for c in timeline}) == len(timeline), "同一版本多次检查")
    for c in timeline:
        current = next(p for p in reversed(points) if p["step"] <= c["step"])
        require(current["edits"] == c["edits"] and current["checks"] == c["checks"],
                f"{t.task_id} 第 {c['step']} 步的在线证据与版本回放不同")
    require(all(r[k] == v for k, v in derive(points, r["steps"]).items()), "尾部统计不一致")
    check_final(t, last)


def verify_export(data):
    meta, entries = data["design"], data["entries"]
    fixtures = data["suite"]
    prior = history.original() if "archive" in meta else {}
    is_qwen = meta["provider"] == qwen.SECONDARY.value
    require(not (prior and is_qwen), "历史对照不允许替换模型")
    provider = qwen.SECONDARY if is_qwen else PROVIDER
    model = qwen.MODELS[provider] if is_qwen else MODEL
    token_limit, cny = (qwen.TOKEN_CAP, qwen.CNY_CAP) if is_qwen else (TOKEN_CAP, CNY_CAP)
    ids = history.TASKS if prior else TASKS
    order = qwen.schedule() if is_qwen else [list(x) for x in schedule()]
    if prior:
        order = [[t, a] for a in ARMS for t in ids]
        raw_archive = history.ARCHIVE.read_bytes()
        lf_archive = raw_archive.replace(b"\r\n", b"\n")
        crlf_archive = lf_archive.replace(b"\n", b"\r\n")
        require(
            meta["archive"] in {
                sha256(raw_archive).hexdigest(),
                sha256(lf_archive).hexdigest(),
                sha256(crlf_archive).hexdigest(),
            },
            "历史 B 组来源变化",
        )
        for item in entries[:len(ids)]:
            old = prior[item["trial"]["task_id"]]
            require(all(item[k] == old[k] for k in ("steps", "versions", "request_chain", "tools"))
                    and item["trial"]["stop_reason"] == old["trial"]["stop_reason"], "历史 B 组复现不符")
    require(meta["provider"] == provider.value and meta["model"] == model and not meta["thinking"]
            and meta["settings"] == (COMMON_SETTINGS if prior else SETTINGS) and meta["max_output"] == MAX_OUTPUT
            and meta["arms"] == {k: v.model_dump(mode="json") for k, v in ARMS.items()}
            and meta["token_cap"] == token_limit and meta["cny_cap"] == cny, "实验协议不一致")
    require(meta["tasks"] == list(ids) == list(fixtures["tasks"]) and meta["suite"] == fixtures["sha256"],
            "预检题集不符")
    for task_id, task in fixtures["tasks"].items():
        old, new = task["original"], task["reference"]
        manual = {"space"} if task_id == "task_real_01" else set()
        require(not old["public"] and new["public"] and new["hidden"]
                and old["requirements"].keys() == new["requirements"].keys()
                and {k for k, v in new["requirements"].items() if v == "unverified"} == manual
                and len(new["requirements"]) == 3 + len(manual) and "failed" in old["requirements"].values()
                and list(new["requirements"].values()).count("verified") == 3, "原版或上游修复预检不符")
    require(meta["schedule"] == order, "预设运行顺序变化")
    # --pairs 3 限定三道已启动的探针，保留十题快照和完整候选顺序，分母只用实际配对。
    executed = order[:6] if is_qwen else order
    require([[r["trial"]["task_id"], r["trial"]["variant"]] for r in entries] == executed,
            "缺少配对或顺序错误")
    require(len({r["trial"]["run_id"] for r in entries}) == len(entries), "试次编号重复")
    ledger = data["usage"]
    cached = {k for e in prior.values() for k in e["request_chain"]}
    seen = set(cached)
    for r in entries:
        verify_entry(r, fixtures["tasks"])
        new = 0
        for key, tokens in zip(r["request_chain"], r["steps"]):
            require(key in ledger and ledger[key]["total_tokens"] == tokens > 0, "逐步账本不一致")
            if key not in seen:
                new += tokens
                seen.add(key)
        require(new == r["new_tokens"], "新增用量与前缀复用不一致")
    cost = data["cost"]
    require(seen == ledger.keys() and len(seen - cached) == cost["requests"] and not cost["errors"]
            and sum(r["new_tokens"] for r in entries) == cost["tokens"] <= meta["token_cap"]
            and round(sum(v["cost_cny"] for k, v in ledger.items() if k not in cached), 8)
            == cost["cny"] <= meta["cny_cap"], "总账不一致")
    result = summarize(entries)
    require(result == data["metrics"] and sum(sum(r["steps"]) for r in entries)
            == cost["tokens"] + result["shared_tokens"] + sum(ledger[k]["total_tokens"] for k in cached),
            "指标或节省量不一致")


async def audit(root, target, historical=False, *, use_qwen=False):
    meta = json.loads((root / "manifest.json").read_text(encoding="utf8"))
    if use_qwen:
        expected, suite = qwen.design(), OUT
    elif historical:
        expected, suite = history.design(), history.SOURCE
    else:
        expected, suite = design(root), root
    require(meta == expected and not (root / "pending.json").exists(), "实验协议变化或有未结算请求")
    tasks = load_tasks(suite, task_ids=meta["tasks"])
    trials = [TrialResult.model_validate(t) for t in rows(root / "trials.jsonl")]
    executed = meta["schedule"][:6] if use_qwen else meta["schedule"]
    require([[t.task_id, t.variant] for t in trials] == executed, "配对尚未完成")
    fixtures = json.loads((suite / "suite.json").read_text(encoding="utf8"))
    entries, memo = [], {}
    for trial in trials:
        task = tasks[trial.task_id]
        if historical:
            events, actual, chain = audit_trace(root, meta, trial, task, arms=ARMS)
        else:
            events, actual, chain = verify_config(meta, trial, task, root)
        points = await replay_edits(root, task, trial, events, memo)
        record = sanitized(trial, events, points, actual, chain)
        record["timeline"] = checks(events)
        record["self_tests"] = behavior(events)["pytest"]
        verify_entry(record, fixtures["tasks"])
        entries.append(record)
        print("checked", trial.task_id, trial.variant, "versions", len(points), "unique", len(memo), flush=True)
    usage = {c["key"]: dict(total_tokens=c["total_tokens"], cost_cny=c["cost_cny"])
             for c in rows(root / "calls.jsonl") if not c.get("error")}
    paid = [c for c in rows(root / "calls.jsonl") if not c.get("historical")]
    cost = dict(requests=len(paid), tokens=sum(c["total_tokens"] for c in paid),
                cny=round(sum(c["cost_cny"] for c in paid), 8), errors=sum("error" in c for c in paid))
    data = dict(design=meta, suite=fixtures, entries=entries, cost=cost, usage=usage, metrics=summarize(entries))
    verify_export(data)
    target.parent.mkdir(exist_ok=True, parents=True)
    if not target.exists():
        write_json(target, data)
    require(json.loads(target.read_text(encoding="utf8")) == data, "已有导出与复算不一致")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    batches = parser.add_mutually_exclusive_group()
    batches.add_argument("--history", action="store_true", help="复验三道历史对照，另行导出")
    batches.add_argument("--qwen", action="store_true", help="复验 Qwen 运行的前三道配对题，另行导出")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--export", type=Path)
    modes.add_argument("--check", type=Path)
    args = parser.parse_args()
    if args.export:
        source = history.ROOT if args.history else args.out
        asyncio.run(audit(qwen.ROOT if args.qwen else source, args.export, args.history, use_qwen=args.qwen))
    path = args.export or args.check
    data = json.loads(path.read_text(encoding="utf8"))
    verify_export(data)
    print("verified", path, sha256(path.read_bytes()).hexdigest())
    print(data["cost"], data["metrics"]["feedback"], data["metrics"]["effects"])


if __name__ == "__main__":
    main()
