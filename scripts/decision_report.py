"""复算技术取舍记录。默认只读脱敏产物，--rebuild-support 才依赖已存的历史运行。"""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path

from agent_harness.config import AgentConfig
from agent_harness.evals.runner import load_benchmark_tasks
from scripts.client_behavior import analyze as clients
from scripts.lesson_eval import probe
from scripts.paid_probe import ARMS, COMMON, MAX_INPUT, MAX_OUTPUT, PROVIDERS, rows
from scripts.paired_effects import analyze
from scripts.probe_environment import CASES, CONCURRENT, DIAGNOSIS
from scripts.retrieval_eval import rank, score_rankings
from scripts.skill_eval import check_task
from scripts.stop_study import OLD_RESULT, check_old, totals, verify_entries
from scripts.study_report import paired, require, summarize, write_json

OUT = OLD_RESULT.parent / "20261215"


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def sensitivity(records, study, left, right):
    """保留同题全部重复。每次去掉整道题，查看净胜数对选题的敏感度。"""
    data = [r for r in records if r["study"] == study and r["variant"] in (left, right)]
    effects = paired(data, [left, right])[right]
    delta = Counter()
    for r in data:
        delta[r["task"]] += (1 if r["variant"] == right else -1) * int(r["passed"])
    net = sum(delta.values())
    remainders = [net - n for n in delta.values()]
    return dict(left=left, right=right, pairs=len(data) // 2, net=net, by_task=dict(sorted(delta.items())),
                leave_one_out=[min(remainders), max(remainders)], **effects)


async def support(suite):
    tasks = {t.task_id: t for t in load_benchmark_tasks(suite)}
    rankings = {k: rank(t.repo_path, t.prompt.partition(" 请定位并修改实现，")[0]) for k, t in tasks.items()}
    verification = suite.parent / "verification.jsonl"
    gold = {r["id"]: set(r["changed"]) for r in rows(verification)}
    metrics = score_rankings(rankings, gold)
    nav, mem = Path("runs/study-navigation-p1-1214"), Path("runs/study-memory-p2-1214")
    memory = read(mem / "study.json")
    source = Path(memory["config"]["memory_file"])
    retired = Path(memory["arms"]["retired"]["memory_file"])
    lessons = probe(suite, source, retired)
    catalog = {k: await check_task(t, Path("examples/project/skills")) for k, t in tasks.items()}
    tools = clients(Path("runs/compare/p1-tools-1214"), set(tasks),
                    kimi_series=Path("runs/compare/p1-kimicode-json-1214"))
    summaries = {}
    for folder in (nav, mem):
        meta = read(folder / "study.json")
        summaries[meta["study"]] = dict(code_sha256=meta["code_sha256"], **analyze(folder))
    return dict(verification_sha256=hashlib.sha256(verification.read_bytes()).hexdigest(),
                retrieval=dict(rankings=rankings, metrics=metrics), lessons=lessons, skills=catalog,
                clients=tools, **summaries)


def check_support(data):
    validation = read(OLD_RESULT / "validation.json")
    gold = {v["id"]: set(v["changed"]) for v in validation}
    index = data["retrieval"]
    require(index["metrics"] == score_rankings(index["rankings"], gold), "检索分数未对齐")
    require(data["skills"].keys() == data["lessons"]["tasks"].keys() ==
            data["clients"]["tasks"].keys() == gold.keys(), "题号不全")
    for name in ("navigation", "memory_lifecycle"):
        report = data[name]
        cases, arms = report["trials"], report["by_arm"]
        require(len(cases) == report["complete"] == report["valid"] - report["unpaired"]
                and report["valid"] + len(report["interrupted"]) == report["attempted"]
                and report["planned"] == report["complete"] + len(arms) * len(report["remaining_groups"]),
                "配对排除数有误")
        require(len({(c["variant"], c["task"], c["repeat"]) for c in cases}) == len(cases), "配对重复")
        for arm, actual in arms.items():
            require(summarize([c for c in cases if c["variant"] == arm]) == actual, "分组结果不符")
        for key, result in report["pairs"].items():
            a, b = key.split("/")
            require(paired(cases, [a, b])[b] == result, "在线配对与汇总不同")
    lessons = data["lessons"]
    for t, row in lessons["tasks"].items():
        require(lessons["retired"] not in row["retired"]
                and all(lessons["sources"][k] != t for k in row["active"] + row["retired"]),
                "经验来源或停用状态不符")
    for c in data["memory_lifecycle"]["trials"]:
        expected = [] if c["variant"] == "none" else lessons["tasks"][c["task"]][c["variant"]]
        require(c["lessons"] == expected, "实际注入与离线检索结果不同")
    comparisons = data["clients"]
    for name, values in comparisons["totals"].items():
        cases = [row[name] for row in comparisons["tasks"].values()]
        require(values["n"] == len(cases) and values["replays"] == sum(bool(c["replay"]) for c in cases)
                and all(values[k] == sum(c[k] for c in cases) for k in ("tokens", "requests", "passed"))
                and values["actions"]["self_test_green_but_failed"] == sum(
                    c["actions"]["last_self_test_green"] and not c["passed"] for c in cases),
                "客户端计数有误")


def check_paid(data):
    tests = data["trials"]
    expected = {f"{p}-{a}": key for p in PROVIDERS for a, (key, _) in ARMS.items()}
    require(len(tests) == len(expected) and {r["variant"]: r["task"] for r in tests} == expected,
            "试次数量或配对不符")
    verify_entries(tests)
    require(data["rechecked"] == sum(r["patch"] for r in tests), "非空补丁复验数量不符")
    for r in tests:
        provider, arm = r["variant"].split("-", 1)
        cfg = AgentConfig(provider=provider)
        require(data["arms"][r["variant"]] == {**COMMON, **ARMS[arm][1]}
                and data["models"][provider] == cfg.model == r["requested_model"]
                and r["served_models"] == [cfg.model], "设置或实际模型不一致")
        usage = r["step_usage"]
        require([p + c for p, c, _, _ in usage] == r["step_tokens"] and
                [sum(v) for v in list(zip(*usage))[:3]] == [r["prompt"], r["generated"], r["cached"]]
                and all(0 < p <= MAX_INPUT and 0 <= c <= MAX_OUTPUT and 0 <= h <= p
                        and price == cfg.estimate_cost_cny(p, c, h) for p, c, h, price in usage)
                and round(sum(u[-1] for u in usage), 8) == r["cost_cny"], "逐轮用量或价格异常")
        require(r["first_edit"] == next(iter(r["edit_steps"]), None)
                and r["completed"] == (r["stop"] == "completed" and r["passed"])
                and len(r["masked_at"]) == r["masked_steps"] and len(r["reminder_steps"]) == r["reminders"],
                "触发或交付记录不符")
        require(r["hidden"] == (r["checkpoints"][-1]["hidden"] if r["checkpoints"] else None)
                and r["steps"] == len(r["context_chars"]), "最终判分或调用轮数错误")
        if r["stable_pass"]:
            require(r["tail_cny"] == round(sum(u[-1] for u in usage[r["stable_pass"]:]), 8),
                    "通过后费用不符")
        require(r["calls"] == Counter(q[1] for q in r["sequence"])
                and r["failures"] == Counter(q[1] for q in r["sequence"] if q[2] != "ok"),
                "工具序列与汇总不符")
    for rec in data["recoveries"]:
        t = next(t for t in tests if t["run_id"] == rec["target"])
        require(rec["reused_tokens"] == sum(t["step_tokens"][:rec["reused"]])
                and rec["variant"] == t["variant"], "复用响应账本不符")
    for hold in data["holds"]:
        cfg = AgentConfig(provider=hold["variant"].split("-")[0])
        require(hold["error"] == "APITimeoutError" and hold["total_tokens"] == MAX_INPUT + MAX_OUTPUT
                and hold["cost_cny"] == cfg.estimate_cost_cny(MAX_INPUT, MAX_OUTPUT), "预留金额有误")
    require(data["errors"].get("APITimeoutError", 0) == len(data["holds"])
            and data["errors"].get("HTTP 429", 0) == sum(r["throttled"] for r in tests), "错误次数不符")
    confirmed = sum(r["tokens"] for r in tests)
    cny = round(sum(r["cost_cny"] for r in tests), 8)
    reserved = confirmed + sum(h["total_tokens"] for h in data["holds"])
    total_cny = round(cny + sum(h["cost_cny"] for h in data["holds"]), 8)
    require(reserved <= data["max_tokens"] and total_cny <= data["max_cny"], "预算超限")
    return dict(tokens=confirmed, estimated_cny=cny, with_holds=reserved, estimated_with_holds=total_cny)


def check_environment(env, paid):
    expected = {(task, variant, target, pids)
                for task, (variants, tests) in CASES.items() for variant in variants for target in tests
                for pids in ((64, 128) if target == CONCURRENT else (64,))}
    seen = {(r["task"], r["variant"], r["target"], r["pids"]) for r in env["checks"]}
    require(seen == expected and len(seen) == len(env["checks"]), "环境复验有缺项或重组")
    trials = {r["variant"]: r for r in paid["trials"]}
    for r in env["checks"]:
        passed = r["verdict"] == "passed"
        require(passed == (r["exit"] == 0) and (not passed or r["counts"].get("passed", 0) > 0),
                "环境复验退出码或用例数不符")
        if r["target"] == ".":
            expected_public = False
            if r["variant"] != "baseline":
                trial = trials[r["variant"]]
                expected_public = trial["public"] if r["at_step"] is None else next(
                    p["public"] for p in trial["checkpoints"] if p["step"] == r["at_step"])
            require(passed == expected_public, "公开验收与相同修改版本不符")


def verify(directory=OUT):
    paid, old, env, other, diag = [read(directory / (f + ".json")) for f in
                                  ("audit", "stopping", "environment", "support", "diagnosis")]
    require(len({d["verification_sha256"] for d in (paid, old, env, other, diag)}) == 1
            and paid["code_sha256"] == env["code_sha256"], "不同题库或代码混合")
    checks = Path(__file__).with_name("probe_cases.py").read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(checks).hexdigest() == diag["cases_sha256"], "事后检查代码已改变")
    expected = {(key, name, step) for key, group in DIAGNOSIS.items()
                for name, steps in group.items() for step in steps}
    require(len(diag["trials"]) == len(expected) and
            {(r["task"], r["variant"], r["step"]) for r in diag["trials"]} == expected,
            "独立行为检查不全")
    for r in diag["trials"]:
        case = next(t for t in old["trials"] + paid["trials"] if
                    (t["task"], t["variant"]) == (r["task"], r["variant"]))
        require(r["step"] in [0, *case["edit_steps"]] and r["results"]
                and all(type(v) is bool for v in r["results"].values()), "无对应行为检查版本")
    usage = check_paid(paid)
    check_environment(env, paid)
    check_old(old["trials"])
    require(totals(old["trials"]) == old["policies"], "历史收尾规则复算失败")
    check_support(other)
    history = read(OLD_RESULT / "trials.json")
    contrasts = {study: sensitivity(history, study, a, b) for study, a, b in (
        ("progress", "off", "on"), ("holdout", "off", "on"), ("retention", "off", "retained"),
        ("guard", "file", "range"))}
    return dict(usage=usage, historical=old["policies"], current=totals(paid["trials"]),
                sensitivity=contrasts)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rebuild-support", type=Path, metavar="SUITE", help="仅使用本地旧运行及源码")
    args = p.parse_args()
    if args.rebuild_support:
        result = asyncio.run(support(args.rebuild_support))
        check_support(result)
        dest = OUT / "support.json"
        if dest.exists():
            require(read(dest) == result, "与已有资料不同")
        else:
            write_json(dest, result)
    print(json.dumps(verify(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
