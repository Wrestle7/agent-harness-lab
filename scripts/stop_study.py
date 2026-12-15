"""离线比较几种收尾条件，触发条件只能读取当时能看到的信号，隐藏结果只用于事后评分。"""
import argparse
import asyncio
import hashlib
from itertools import groupby
import json
from pathlib import Path

from agent_harness.evals.runner import TrialResult, load_benchmark_tasks
from agent_harness.trace import read_trace
from scripts.paid_probe import rows
from scripts.probe_audit import behavior, rebuild, tail_metrics
from scripts.study_report import detail, require, write_json

ROOT = Path(__file__).resolve().parents[1]
OLD_RESULT = ROOT / "benchmarks_real/results/20261214"
POLICIES = ("any_green", "check_green", "first_edit", "every_edit")


def first_greens(sequence):
    """仅在完整轮次结束后判断，成功测试后仍有写入则作废。每一版最多触发一次。"""
    active, greens = None, {}
    for step, turn in groupby(sequence, key=lambda item: item[0]):
        green = False
        for _, name, result in turn:
            if name == "edit_file" and result == "ok":
                active, green = step, False
            elif name == "run_pytest" and result == "ok":
                green = True
        if green and active is not None:
            greens.setdefault(active, step)
    return greens


def choose(policy, sequence, public):
    # 将隐藏结论从选择器接口中排除。未触发时保持记录里的执行结果。
    if policy not in POLICIES:
        raise ValueError(policy)
    checks = 0
    if policy in ("any_green", "check_green"):
        candidates = first_greens(sequence).items()
    else:
        edits = sorted(public)
        if policy == "first_edit":
            edits = edits[:1]
        candidates = ((s, s) for s in edits)
    for edit, trigger in candidates:
        if policy == "any_green":
            return edit, trigger, checks
        checks += 1
        if public[edit]:
            return edit, trigger, checks
    return None, None, checks


def score(entry, policy):
    checkpoints = {p["step"]: p for p in entry["checkpoints"]}
    public = {step: p["public"] for step, p in checkpoints.items()}
    edit, trigger, checks = choose(policy, entry["sequence"], public)
    before = entry["passed"]
    event = checkpoints[edit] if edit is not None else None
    after = before if event is None else event["hidden"] is True
    return dict(task=entry["task"], variant=entry["variant"], checks=checks, edit=edit,
                trigger=trigger, before=before, after=after,
                public_false=bool(event and not event["public"]),
                hidden_false=bool(event and event["public"] and not event["hidden"]),
                tail_tokens=0 if trigger is None else sum(entry["step_tokens"][trigger:]))


def totals(entries):
    result = {}
    for policy in POLICIES:
        decisions = [score(e, policy) for e in entries]
        counters = {k: sum(d[k] for d in decisions)
                    for k in ("checks", "before", "after", "public_false", "hidden_false", "tail_tokens")}
        result[policy] = dict(**counters, n=len(entries), tokens=sum(e["tokens"] for e in entries),
                              triggers=sum(d["trigger"] is not None for d in decisions),
                              wins=sum(d["after"] and not d["before"] for d in decisions),
                              losses=sum(not d["after"] and d["before"] for d in decisions))
    return result


def verify_entries(entries):
    for e in entries:
        checks = e["checkpoints"]
        order = e["sequence"]
        steps = [s for s, n, status in order if n == "edit_file" and status == "ok"]
        require(steps == e["edit_steps"], "成功编辑与执行顺序不一致")
        require(sorted(set(steps)) == [p["step"] for p in checks], "有未验收的编辑版本")
        require([p["edits"] for p in checks] ==
                [sum(s <= p["step"] for s in steps) for p in checks], "编辑次数不一致")
        require(sum(e["step_tokens"]) == e["tokens"] and len(e["step_tokens"]) == e["steps"],
                "逐轮用量与汇总不符")
        require(all(1 <= s <= e["steps"] for s, _, _ in order)
                and sorted(order, key=lambda r: r[0]) == order, "工具顺序或步号错误")
        for p in checks:
            require((p["hidden"] is not None) == p["public"], "隐藏验收阶段错误")
        if checks:
            require(checks[-1]["public"] == e["public"] and
                    (checks[-1]["hidden"] is True) == e["passed"], "最终版本结论不同")
        else:
            require(not (e["public"] or e["passed"] or e["patch"]), "无编辑却有成绩或补丁")
        first = next((p["step"] for p in checks if p["hidden"]), None)
        last_bad = max((p["step"] for p in checks if not p["hidden"]), default=0)
        stable = next((p["step"] for p in checks if p["step"] > last_bad), None)
        require(e["first_pass"] == first and e["stable_pass"] == stable
                and e["first_public"] == next((p["step"] for p in checks if p["public"]), None),
                "首次通过或稳定通过的步号错误")
        require(e["tail_tokens"] == (None if stable is None else sum(e["step_tokens"][stable:])),
                "通过后用量不符")


def check_old(entries):
    gold = json.loads((OLD_RESULT / "trials.json").read_text(encoding="utf8"))
    expected = {(r["task"], r["variant"]): r for r in gold if r["study"] == "retention"}
    require(len(entries) == len(expected) == 60 and
            {(r["task"], r["variant"]) for r in entries} == expected.keys(), "缺少历史对照")
    for item in entries:
        prev = expected[item["task"], item["variant"]]
        require(all(item[k] == prev[k] for k in ("steps", "public", "passed", "completed", "tokens", "patch")),
                "与原始报告不一致")
    verify_entries(entries)


async def history(suite, run, destination):
    meta = json.loads((run / "study.json").read_text(encoding="utf8"))
    require(meta["study"] == "retention" and Path(meta["suite"]).resolve() == suite.resolve(),
            "仅核对原始 retention 批次")
    require(hashlib.sha256((suite.parent / "verification.jsonl").read_bytes()).hexdigest()
            == meta["verification_sha256"], "验收清单改变")
    tasks = {t.task_id: t for t in load_benchmark_tasks(suite)}
    trials = [TrialResult.model_validate(t) for t in rows(run / "trials.jsonl")]
    require(len(trials) == 60 and len({t.run_id for t in trials}) == 60, "重复或缺失试次")
    entries = []
    for t in sorted(trials, key=lambda t: (t.variant, t.task_id)):
        task = tasks[t.task_id]
        require(not t.error and not t.patch_error and Path(t.run_id).name == t.run_id
                and hashlib.sha256(task.prompt.encode()).hexdigest() == meta["tasks"][t.task_id],
                "任务或试次异常")
        base = detail(run, t, meta)
        events = read_trace(run / "traces" / (t.run_id + ".jsonl"))
        steps, checkpoints = await rebuild(run, t, task, events)
        entry = {k: base[k] for k in ("task", "variant", "steps", "tokens", "passed", "completed",
                                      "public", "patch")}
        usage = [e.payload["usage"]["total_tokens"] for e in events if e.event_type == "llm_response"]
        entry.update(checkpoints=checkpoints, sequence=behavior(events)["sequence"],
                     edit_steps=steps, step_tokens=usage, **tail_metrics(events, checkpoints))
        entries.append(entry)
        print(t.variant, t.task_id, len(checkpoints), flush=True)
    check_old(entries)
    result = dict(study=meta["study"], source_code_sha256=meta["code_sha256"],
                  verification_sha256=meta["verification_sha256"], trials=entries, policies=totals(entries))
    if destination.exists():
        require(result == json.loads(destination.read_text(encoding="utf8")), "与原有复验记录不同")
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_json(destination, result)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("file", type=Path, help="原有导出，或 --rebuild 时待写出的文件")
    p.add_argument("--rebuild", type=Path, nargs=2, metavar=("SUITE", "RUN"), help="在 Docker 重新验收历史批次")
    args = p.parse_args()
    if args.rebuild:
        asyncio.run(history(*args.rebuild, args.file))
    data = json.loads(args.file.read_text(encoding="utf8"))
    entries = data["trials"]
    if data.get("study") == "retention":
        check_old(entries)
        require(totals(entries) == data["policies"], "历史决策复算结果不同")
    else:
        verify_entries(entries)
    print(len(entries), "试次", sum(len(e["checkpoints"]) for e in entries), "个修改版本")
    for name, row in totals(entries).items():
        print(name, row)


if __name__ == "__main__":
    main()
