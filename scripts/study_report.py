"""只读取本地试次与轨迹。核对实验设计、预算、补丁回放后导出统计及白名单事件。"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import tempfile

from agent_harness.evals.runner import TrialResult, _classify_bad_case
from agent_harness.loop.explorer import READ_ONLY
from agent_harness.trace import read_trace


TOOLS = READ_ONLY | {"edit_file", "run_pytest", "update_plan", "load_skill", "create_file", "run_command"}
CLIENTS = ("harness", "kimicode", "opencode")
COMPARISON_TOOLS = {"list_files", "read_file", "grep", "run_pytest", "edit_file"}


def write_json(path, data):
    with path.open("x", encoding="utf8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def safe_event(event):
    """不用字符串替换做脱敏。只投影步骤、固定枚举、布尔值与数量。"""
    p = event.payload
    kind = event.event_type
    row = {"step": int(event.step), "event": kind}
    if kind == "llm_response":
        row["tokens"] = int(p["usage"]["total_tokens"])
        row["tool_calls"] = len(p.get("tool_names", []))
    elif kind == "tool_result":
        row.update(tool=p["name"] if p["name"] in TOOLS else "other", ok=bool(p["ok"]))
    elif kind == "context_masked":
        row["masked"] = int(p.get("masked_count", 0))
    elif kind not in {"run_started", "run_finished", "guardrail_triggered", "progress_reminder",
                       "verifier_check", "plan_updated", "plan_replanned", "checkpoint_saved"}:
        return None
    return row


def require(condition, message):
    if not condition:
        raise ValueError(message)


def detail(run, trial, meta):
    trace_root = (run / "traces").resolve()
    trace = (trace_root / (trial.run_id + ".jsonl")).resolve(strict=True)
    require(trace.parent == trace_root, "轨迹路径越界")
    events = read_trace(trace)
    require(events and all(e.run_id == trial.run_id for e in events), "轨迹试次混杂")
    start = [e.payload for e in events if e.event_type == "run_started"]
    end = [e.payload for e in events if e.event_type == "run_finished"]
    require(len(start) == len(end) == 1, f"{trial.run_id} 缺少唯一的开始和结束事件")
    prompt_hash = hashlib.sha256(start[0]["task"].encode()).hexdigest()
    require(meta["tasks"][trial.task_id] == prompt_hash and meta["model"] == start[0]["model"],
            f"{trial.run_id} 题面或模型不一致")
    require(end[0]["stop_reason"] == trial.stop_reason and
            end[0]["budget"]["total_tokens"] == trial.total_tokens, f"{trial.run_id} 终态不一致")
    for name, value in meta["arms"][trial.variant].items():
        if name in start[0]:
            require(start[0][name] == value, f"{trial.run_id} 实验配置不符 {name}")
    calls, failures, edit_paths, edit_steps, repeated = Counter(), Counter(), {}, set(), set()
    first = None
    costs, paths, reminders, lessons, skill_loads = {}, {}, 0, 0, 0
    child_steps = child_tokens = child_calls = 0
    ranked = 0
    for e in events:
        p = e.payload
        if e.event_type == "llm_response":
            costs[e.step] = p["usage"]
        elif e.event_type == "tool_call" and p["name"] == "edit_file":
            try:
                obj = json.loads(p["arguments_raw"])
                if isinstance(obj, dict) and isinstance(obj.get("path"), str):
                    paths[p["id"]] = obj["path"].removeprefix("./").replace("\\", "/")
            except json.JSONDecodeError:
                pass
        elif e.event_type == "tool_result":
            name = p["name"] if p["name"] in TOOLS else "other"
            calls[name] += 1
            if not p["ok"]:
                failures[name] += 1
            if name == "edit_file":
                edit_steps.add(e.step)
                path = paths.get(p["tool_call_id"])
                if path and edit_paths.setdefault(path, e.step) < e.step:
                    repeated.add(e.step)
                if p["ok"] and first is None:
                    first = e.step
            if name == "load_skill" and p["ok"]:
                skill_loads += 1
        elif e.event_type == "memory_loaded":
            lessons += len(p["lesson_ids"])
        elif e.event_type == "progress_reminder":
            reminders += 1
        elif e.event_type == "retrieval_ranked":
            ranked += len(p["paths"])
        elif e.event_type == "explorer_finished":
            require(p["child_run_id"] == trial.run_id + "-explorer", "子任务身份不一致")
            sub = read_trace(trace_root / "exploration" / (trial.run_id + "-explorer.jsonl"))
            require(all(s.run_id == p["child_run_id"] for s in sub), "混入其他探索任务")
            usage = [s.payload["usage"] for s in sub if s.event_type == "llm_response"]
            child_steps = len(usage)
            child_tokens = sum(u["total_tokens"] for u in usage)
            child_calls = sum(1 for s in sub if s.event_type == "tool_call")
            require(child_steps == p["steps"] and child_tokens == p["total_tokens"] and
                    child_calls == sum(p["calls"].values()) and all(
                        s.payload["name"] in READ_ONLY for s in sub if s.event_type == "tool_result" and s.payload["ok"]
                    ), "探索子任务工具或预算与主轨迹不一致")
    require(sum(u["total_tokens"] for u in costs.values()) + child_tokens == trial.total_tokens,
            f"{trial.run_id} 父子 token 统计不一致")
    require(len(costs) + child_steps == trial.steps_used, f"{trial.run_id} 步数统计不一致")
    require(trial.passed == bool(trial.public_passed and trial.hidden_passed), "双测计分不一致")
    require(not trial.passed or trial.patch_path, "通过但无交付补丁")
    status = "PASS" if trial.completed_and_passed else _classify_bad_case(trial)
    return dict(task=trial.task_id, variant=trial.variant, repeat=trial.trial_index, passed=trial.passed,
                completed=trial.completed_and_passed, public=trial.public_passed, observation=status,
                tokens=trial.total_tokens, generated=trial.completion_tokens, estimate=trial.cost_usd,
                seconds=trial.latency_sec, steps=trial.steps_used, first_edit=first, calls=calls,
                failures=failures, child_tokens=child_tokens, child_calls=child_calls, child_steps=child_steps,
                edit_tokens=sum(costs[k]["completion_tokens"] for k in edit_steps),
                repeat_edit_tokens=sum(costs[k]["completion_tokens"] for k in repeated),
                reminders=reminders, memory=lessons, loaded=skill_loads, ranked=ranked, patch=bool(trial.patch_path))


def summarize(rows):
    counts = {key: sum(r[key] for r in rows) for key in (
        "passed", "completed", "public", "tokens", "steps", "generated", "patch", "edit_tokens",
        "repeat_edit_tokens", "reminders", "memory", "loaded", "ranked", "child_tokens", "child_steps", "child_calls")}
    edits = [r["first_edit"] for r in rows if r["first_edit"] is not None]
    return dict(n=len(rows), **counts, no_edit=len(rows) - len(edits), median_first_edit=median(edits) if edits else None,
                estimated_usd=round(sum(r["estimate"] for r in rows), 6),
                median_sec=round(median(r["seconds"] for r in rows), 3),
                observations=dict(Counter(r["observation"] for r in rows)),
                calls=dict(sum((Counter(r["calls"]) for r in rows), Counter())),
                failures=dict(sum((Counter(r["failures"]) for r in rows), Counter())))


def paired(rows, arms):
    groups = {arm: {(r["task"], r["repeat"]): r for r in rows if r["variant"] == arm} for arm in arms}
    base = groups[arms[0]]
    require(base and all(g.keys() == base.keys() for g in groups.values()), "缺少完整配对")
    tasks = sorted({k[0] for k in base})
    result = {}
    for arm, other in list(groups.items())[1:]:
        delta = {k: int(other[k]["passed"]) - int(a["passed"]) for k, a in base.items()}
        task_delta = [sum(d for (t, _), d in delta.items() if t == task) for task in tasks]
        result[arm] = dict(baseline=arms[0], wins=sum(d > 0 for d in delta.values()),
                           losses=sum(d < 0 for d in delta.values()), ties=sum(d == 0 for d in delta.values()),
                           improved_tasks=sum(d > 0 for d in task_delta), worse_tasks=sum(d < 0 for d in task_delta),
                           token_delta=sum(other[k]["tokens"] - base[k]["tokens"] for k in base))
    return result


def report(run, *, require_replay):
    meta = json.loads((run / "study.json").read_text(encoding="utf8"))
    trials = [TrialResult.model_validate_json(s) for s in (run / "trials.jsonl").read_text(encoding="utf8").splitlines()]
    keys = {(r.task_id, r.variant, r.trial_index) for r in trials}
    require(len(keys) == len(trials) == len(meta["jobs"]) and keys == set(map(tuple, meta["jobs"])),
            f"{run.name} 试次重复或不完整")
    require(len({r.run_id for r in trials}) == len(trials) and not any(t.error or t.patch_error for t in trials),
            "试次有异常或编号重复")
    require(all(re.fullmatch(r"task_(?:real_)?\d\d(?:_[a-z0-9_]+)?", r.task_id) for r in trials), "非法任务 ID")
    patches = {t.run_id: t for t in trials if t.patch_path}
    verified = set()
    for replay in run.glob("replay-*.json"):
        for row in json.loads(replay.read_text(encoding="utf8")):
            trial = patches[row["run_id"]]
            require(row["same"] and (row["public"], row["hidden"], row["reason"]) == (
                trial.public_passed, trial.hidden_passed, trial.verifier_reason), "回放与首次验收不一致")
            verified.add(row["run_id"])
    require(not require_replay or verified == patches.keys(), f"{run.name} 补丁未全部复核")
    rows = [detail(run, t, meta) for t in sorted(trials, key=lambda t: (t.task_id, t.trial_index, t.variant))]
    arms = list(meta["arms"])
    by_arm = {a: summarize([r for r in rows if r["variant"] == a]) for a in arms}
    matrix = {task: {a: sum(r["passed"] for r in rows if r["task"] == task and r["variant"] == a)
                     for a in arms} for task in sorted(meta["tasks"])}
    label = meta["study"]
    if label == "fold" and not {"task_09_kv_transaction", "task_10_mini_orm_query"} & set(matrix):
        label = "transfer"
    return dict(study=label, code_sha256=meta["code_sha256"], model=meta["model"],
                seed=meta["seed"], n=len(rows), rechecked=len(verified), patches=len(patches),
                arms=by_arm, pairs=paired(rows, arms), per_task=matrix), rows


def compare_clients(directories: list[Path]):
    table = {}
    for directory in directories:
        for name in CLIENTS:
            path = directory / (name + ".json")
            if not path.is_file():
                continue
            row = json.loads(path.read_text(encoding="utf8"))
            key = row["task"]
            require(re.fullmatch(r"task_real_\d\d", key) and name == row["client"], "任务与客户端不符")
            values = table.setdefault(key, {})
            require(name not in values and row["model"] == "deepseek-chat", "重复结果或模型不一致")
            require(1 <= row["requests"] <= 25 and row["tokens"] and row["estimate"] is not None,
                    "预算超限或用量不全")
            require(not row["passed"] or row["replay"], "成功试次必须回放")
            seq = row["sequence"]
            require(Counter(s.rstrip("!") for s in seq) == row["tool_counts"], "工具记录不符合比较协议")
            values[name] = {k: row[k] for k in ("passed", "verifier", "requests", "tokens", "estimate",
                                                 "termination", "replay", "tool_counts")}
            values[name]["first_edit_call"] = seq.index("edit_file") + 1 if "edit_file" in seq else None
    return {"model": "deepseek-chat", "totals": client_totals(table), "tasks": dict(sorted(table.items()))}


def client_totals(table):
    require(table and all(set(v) == set(CLIENTS) for v in table.values()), "缺少同题对照客户端")
    totals = {}
    for client in CLIENTS:
        group = [r[client] for r in table.values()]
        for row in group:
            counts = row["tool_counts"]
            require(set(counts) <= COMPARISON_TOOLS and all(type(n) is int and n >= 0 for n in counts.values()),
                    "工具记录不符合比较协议")
            require(1 <= row["requests"] <= 25 and row["tokens"] > 0 and row["estimate"] >= 0, "客户端用量有误")
            require(row["passed"] == (row["verifier"] == "public_and_hidden_passed")
                    and (not row["passed"] or row["replay"]), "客户端验收或回放结果不符")
            first = row["first_edit_call"]
            require(first is None or (counts.get("edit_file") and 1 <= first <= sum(counts.values())),
                    "首次编辑序号越界")
        totals[client] = dict(n=len(group), passed=sum(r["passed"] for r in group),
                              requests=sum(r["requests"] for r in group), tokens=sum(r["tokens"] for r in group),
                              replays=sum(r["replay"] for r in group),
                              estimated_usd=round(sum(r["estimate"] for r in group), 6),
                              tools=dict(sum((Counter(r["tool_counts"]) for r in group), Counter())))
    return totals


def verify_export(directory: Path):
    """不需要原始对话或 API Key 即可复算逐题分数、配对胜负与汇总用量。"""
    studies = json.loads((directory / "studies.json").read_text(encoding="utf8"))
    rows = json.loads((directory / "trials.json").read_text(encoding="utf8"))
    keys = {(r["study"], r["task"], r["variant"], r["repeat"]) for r in rows}
    require(len(keys) == len(rows) and set(studies) == {r["study"] for r in rows}, "明细重复或缺少实验")
    require(rows and all((not r["completed"] or r["passed"]) and
                         (not r["passed"] or (r["public"] and r["patch"])) and
                         r["completed"] == (r["observation"] == "PASS") for r in rows), "交付状态不符")
    for name, item in studies.items():
        batch = [row for row in rows if row["study"] == name]
        arms = list(item["arms"])
        require(len(batch) == item["n"] and set(arms) == {r["variant"] for r in batch}, "试次数或分组不符")
        require(item["pairs"] == paired(batch, arms), "配对结论不符")
        require(sum(r["patch"] for r in batch) == item["patches"] == item["rechecked"], "补丁覆盖数不符")
        require(set(item["per_task"]) == {r["task"] for r in batch}, "任务集合不符")
        for arm in arms:
            group = [r for r in batch if r["variant"] == arm]
            require(summarize(group) == item["arms"][arm], f"{name}/{arm} 汇总值不符")
            for task, counts in item["per_task"].items():
                require(counts[arm] == sum(r["passed"] for r in group if r["task"] == task), "逐题分数不符")
    clients = directory / "clients.json"
    if clients.is_file():
        data = json.loads(clients.read_text(encoding="utf8"))
        require(data["model"] == "deepseek-chat" and data["totals"] == client_totals(data["tasks"]),
                "客户端汇总值不符")
        print("同题客户端复算通过", len(data["tasks"]), "题", len(CLIENTS), "个客户端")
    print("脱敏报告复算通过", len(studies), "组实验", len(rows), "次运行")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("batches", type=Path, nargs="*")
    parser.add_argument("--verify-export", type=Path, help="离线复算已发布的脱敏统计")
    parser.add_argument("--compare", type=Path, nargs="+", help="需要合并的同题客户端目录")
    parser.add_argument("--require-replay", action="store_true")
    parser.add_argument("--sample", type=Path, help="选一条轨迹，仅导出白名单字段")
    args = parser.parse_args()
    if args.verify_export:
        if args.batches or args.sample or args.require_replay or args.compare:
            parser.error("--verify-export 单独使用")
        verify_export(args.verify_export)
        return
    if not args.batches:
        parser.error("请指定实验目录")
    result, records = {}, []
    for batch in args.batches:
        item, rows = report(batch, require_replay=args.require_replay)
        require(item["study"] not in result, "请一次只汇总同名实验的一个批次")
        result[item["study"]] = item
        records.extend({"study": item["study"], **r} for r in rows)
        print(item["study"], item["n"], item["rechecked"], item["pairs"])
    Path("runs").mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="report-", dir="runs"))
    write_json(output / "studies.json", result)
    write_json(output / "trials.json", records)
    if args.compare:
        write_json(output / "clients.json", compare_clients(args.compare))
    if args.sample:
        sample = [safe_event(e) for e in read_trace(args.sample)]
        write_json(output / "trace.sample.json", [r for r in sample if r])
    print(output)


if __name__ == "__main__":
    main()
