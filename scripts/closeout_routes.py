"""对照已经出现的代码版本和预算事件，不改写任何后续模型动作。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.closeout_audit import verify_export
from scripts.study_report import require, write_json


def timing(entry, mode):
    points = entry["versions"]
    last = entry["trial"]["steps_used"]
    scheduled = {}
    for step in entry["signals"]["coverage_check"]:
        point = next(p for p in reversed(points) if p["step"] <= step)
        scheduled[point["edits"]] = step
    require(len(scheduled) == entry["trial"]["closeout"]["coverage_runs"], "同版重复检查或未执行")
    # 三条路线都保留真实交卷时的检查。提前查过且未再编辑，同版不重复执行。
    candidates = [p for p in points if p["edits"] and p["step"] < last]
    for point in candidates[:{"observed": 0, "first": 1, "every": len(candidates)}[mode]]:
        scheduled[point["edits"]] = point["step"]
    checks = [dict(step=scheduled[p["edits"]], version=p["version_key"],
                   failures=[k for k, v in p["checks"].items() if v == "failed"],
                   mixed={"failed", "verified"} <= set(p["checks"].values()),
                   unavailable="unverified" in p["checks"].values())
              for p in points if p["edits"] in scheduled]
    return dict(task=entry["trial"]["task_id"], arm=entry["trial"]["variant"], checks=checks,
                first_gap=next((c["step"] for c in checks if c["failures"] and c["step"] < last), None))


def coverage_timing(data):
    entries = [r for r in data["entries"] if data["design"]["arms"][r["trial"]["variant"]]["coverage"]]
    out = {}
    for mode in ("observed", "first", "every"):
        details = [timing(r, mode) for r in entries]
        checks = [c for row in details for c in row["checks"]]
        out[mode] = dict(
            trials=len(details), checks=len(checks), reached=sum(bool(d["checks"]) for d in details),
            with_actionable_failure=sum(d["first_gap"] is not None for d in details),
            mixed_checks=sum(c["mixed"] for c in checks),
            distinct_mixed_versions=len({c["version"] for c in checks if c["mixed"]}),
            unavailable=sum(c["unavailable"] for c in checks), details=details,
        )
    return out


def fixed_three(entry, max_steps):
    """只改变提示时间。状态、版本和终止步都来自实际轨迹，后续模型选择未知。"""
    last_phase, last_rev, result = "", None, []
    announced = False
    for step, phase, revision in entry["decision_phases"]:
        if last_rev != revision:
            last_phase, announced = "", False
        last_rev = revision
        announced |= step in entry["signals"]["completion_hint"]
        if max_steps - step + 1 <= 3 and phase != last_phase:
            last_phase = phase
            if not (phase == "deliver" and announced):
                result.append([step, phase])
    return result


def budget_timing(data):
    items = []
    for r in data["entries"]:
        arm = r["trial"]["variant"]
        if data["design"]["arms"][arm]["budget"] != "adaptive":
            continue
        fixed = fixed_three(r, data["design"]["settings"]["max_steps"])
        actual = r["budget_phases"]
        items.append(dict(task=r["trial"]["task_id"], arm=arm, adaptive=actual, fixed=fixed,
                          earlier=bool(actual and (not fixed or actual[0][0] < fixed[0][0]))))
    return dict(trials=len(items), earlier=sum(i["earlier"] for i in items),
                adaptive_count=sum(len(i["adaptive"]) for i in items),
                fixed_count=sum(len(i["fixed"]) for i in items), details=items)


def disposition(entry):
    t, last = entry["trial"], entry["versions"][-1]
    if not last["edits"]:
        return "no_edit"
    if not last["net_files"]:
        return "zero_diff"
    if last["syntax_error"]:
        return "syntax_error"
    if not t["public_passed"]:
        return "public_failed" if t["verifier_reason"] == "pytest_failed" else "collection_or_runtime"
    if t["hidden_passed"] is False:
        return "hidden_failed"
    return "delivered" if t["stop_reason"] == "completed" else "passed_without_delivery"


def routes(data):
    verify_export(data)
    return dict(coverage=coverage_timing(data), budget=budget_timing(data),
                outcomes=dict(Counter(disposition(e) for e in data["entries"])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = {}
    for path in args.files:
        data = json.loads(path.read_text(encoding="utf8"))
        provider = data["design"]["provider"]
        value = routes(data)
        result[provider] = value
        print(provider, value["outcomes"])
        for k, v in value["coverage"].items():
            print(k, {key: n for key, n in v.items() if key != "details"})
        print("budget", {key: n for key, n in value["budget"].items() if key != "details"})
    if args.out:
        if not args.out.exists():
            write_json(args.out, result)
        require(json.loads(args.out.read_text(encoding="utf8")) == result, "离线对照归档与复算不符")


if __name__ == "__main__":
    main()
