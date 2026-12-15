"""同题比较。工具顺序来自真实调用结果，不把 CLI 退出码当成测试成绩。"""
import argparse
from itertools import combinations
import json
from pathlib import Path
import shutil
from statistics import median
import tempfile

from scripts.study_report import CLIENTS, COMPARISON_TOOLS, compare_clients, require, write_json


def actions(sequence):
    allowed = COMPARISON_TOOLS | {tool + "!" for tool in COMPARISON_TOOLS}
    require(all(item in allowed for item in sequence), "工具序列含未授权的动作")
    edits = [i for i, name in enumerate(sequence) if name == "edit_file"]
    checks = [i for i, name in enumerate(sequence) if name in {"run_pytest", "run_pytest!"}]
    rejected = [i for i, name in enumerate(sequence) if name == "edit_file!"]
    red = [i for i in checks if sequence[i] == "run_pytest!"]
    final = [i for i in checks if edits and i > edits[-1]]
    return {
        "first_edit_call": edits[0] + 1 if edits else None,
        "no_edit": not edits,
        "tested_before_edit": bool(edits and checks and checks[0] < edits[0]),
        "tested_after_last_edit": bool(final),
        "last_self_test_green": bool(final and sequence[final[-1]] == "run_pytest"),
        "failed_self_test": bool(red),
        "edited_after_failure": bool(red and edits and edits[-1] > red[0]),
        "rejected_edit": bool(rejected),
        "recovered_edit": bool(rejected and edits and edits[-1] > rejected[0]),
        "reads": sum(name.rstrip("!") in {"grep", "list_files", "read_file"} for name in sequence),
        "successful_edits": len(edits),
        "test_calls": len(checks),
    }


def analyze(series: Path, expected: set[str], *, kimi_series: Path | None = None):
    # 改变传输协议时按整个客户端切换批次，禁止按题挑选最优结果。
    with tempfile.TemporaryDirectory(dir="runs", prefix="behaviors-") as tmp:
        selected = Path(tmp)
        for client in CLIENTS:
            source = kimi_series if client == "kimicode" and kimi_series else series
            for path in sorted(source.glob(f"task_real_*/{client}.json")):
                key = path.parent.name.partition("-")[0]
                if key not in expected:
                    continue
                row = json.loads(path.read_text(encoding="utf8"))
                require(row["task"] == key and row["client"] == client, "客户端或任务错位")
                if client == "kimicode" and kimi_series:
                    require(row.get("transport") == "http-json", "重跑批次须使用无通知流的 HTTP JSON")
                dest = selected / key / path.name
                dest.parent.mkdir(exist_ok=True)
                require(not dest.exists(), "同一题同一客户端出现多个结果")
                shutil.copyfile(path, dest)
        return summarize_selection(sorted(selected.iterdir()), expected)


def summarize_selection(dirs, expected):
    result = compare_clients(dirs)
    tasks = result["tasks"]
    require(set(tasks) == expected, "同题比较的任务不全或混入其他任务")
    protocol = None
    prompts = {}
    for folder in dirs:
        for client in CLIENTS:
            file = folder / f"{client}.json"
            if not file.exists():
                continue
            row = json.loads(file.read_text(encoding="utf8"))
            key = row["task"]
            require(prompts.setdefault(key, row["task_sha256"]) == row["task_sha256"], "对照题面不同")
            protocol = protocol or row["protocol"]
            require(protocol == row["protocol"] and set(protocol["tools"]) == COMPARISON_TOOLS
                    and protocol["temperature"] == 0 and protocol["requests"] == 25, "客户端配置有差异")
            stats = actions(row["sequence"])
            require(stats["first_edit_call"] == tasks[key][client]["first_edit_call"], "首次有效编辑不一致")
            tasks[key][client]["actions"] = stats
    for client in CLIENTS:
        rows = [t[client] for t in tasks.values()]
        first = [r["first_edit_call"] for r in rows if r["first_edit_call"] is not None]
        totals = {k: sum(r["actions"][k] for r in rows)
                  for k in rows[0]["actions"] if k != "first_edit_call"}
        totals["median_first_edit_call"] = median(first) if first else None
        totals["self_test_green_but_failed"] = sum(
            r["actions"]["last_self_test_green"] and not r["passed"] for r in rows)
        totals["zero_exit_failed"] = sum(r["termination"] == "cli_exit_0" and not r["passed"] for r in rows)
        result["totals"][client]["actions"] = totals
    result["protocol"] = protocol
    result["pairs"] = {}
    for a, b in combinations(CLIENTS, 2):
        result["pairs"][f"{a}/{b}"] = {
            key: [k for k, pair in tasks.items() if (pair[a]["passed"], pair[b]["passed"]) == cond]
            for key, cond in (("a_only", (True, False)), ("b_only", (False, True)),
                              ("both", (True, True)), ("neither", (False, False)))
        }
    return result


def main():
    p = argparse.ArgumentParser(description="同模型、同工具、同任务下的实际动作对照")
    p.add_argument("series", type=Path)
    p.add_argument("--kimi-series", type=Path, help="按整个客户端使用指定的 HTTP JSON 复测批次")
    p.add_argument("--tasks", nargs="+", help="默认要求完整开源题库，子集需明确指定")
    args = p.parse_args()
    manifest = json.loads(Path("benchmarks_real/manifest.json").read_text(encoding="utf8"))
    expected = {row["id"] for row in manifest}
    if args.tasks:
        require(set(args.tasks) <= expected and len(set(args.tasks)) == len(args.tasks), "题号重复或不存在")
        expected = set(args.tasks)
    result = analyze(args.series, expected, kimi_series=args.kimi_series)
    out = Path(tempfile.mkdtemp(prefix="behavior-", dir="runs")) / "clients.json"
    write_json(out, result)
    print(out)
    for key, stats in result["totals"].items():
        print(key, stats["passed"], stats["n"], stats["actions"])


if __name__ == "__main__":
    main()
