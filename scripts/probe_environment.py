"""只对照选定的上游测试、公开验收及资源上限。每个格子独立副本，不调用模型。"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import shutil

from agent_harness.evals.runner import TrialResult, load_benchmark_tasks
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.sandbox.docker import DockerSandboxLimits, run_command_in_docker
from agent_harness.sandbox.patch import inspect_patch
from agent_harness.trace import read_trace
from scripts.paid_probe import manifest, rows
from scripts.probe_audit import apply_edits, successful_edits
from scripts.study_report import require, write_json

CONCURRENT = "tests/test_more.py::TestConcurrentTee::test_concurrent_consumers"
CASES = {
    "task_real_06": (("baseline", "ark-smoke"), ("tests/test_utils.py", "tests/test_tags.py", ".")),
    "task_real_17": (("baseline", "ark-reminder-off", "siliconflow-reminder-on"), (CONCURRENT, ".")),
    "task_real_19": (("baseline", "ark-compact"), ("tests/test_requirements.py", ".")),
}

# 每个元组为已记录的策略和要检查的步骤。0 是未经修改的起点。
DIAGNOSIS = {
    "task_real_01": {"retained": [0, 10, 12], "off": [9, 10]},
    "task_real_06": {"ark-smoke": [0, 12, 13]},
    "task_real_11": {"retained": [0, 19, 20]},
    "task_real_17": {"siliconflow-reminder-on": [0, 16, 23], "ark-reminder-off": [25]},
}


async def diagnose(suite, run, older, meta):
    prior = json.loads((older / "study.json").read_text(encoding="utf8"))
    require(prior["study"] == "retention" and prior["verification_sha256"] == meta["verification_sha256"],
            "历史题库不符")
    tasks = {t.task_id: t for t in load_benchmark_tasks(suite)}
    cases = Path(__file__).with_name("probe_cases.py")
    out = []
    for key, variants in DIAGNOSIS.items():
        for variant, steps in variants.items():
            folder = older if variant in {"retained", "off"} else run
            matches = [t for t in rows(folder / "trials.jsonl") if t["task_id"] == key and t["variant"] == variant]
            require(len(matches) == 1, "诊断需要唯一试次")
            trial = TrialResult.model_validate(matches[0])
            require(Path(trial.run_id).name == trial.run_id, "试次编号异常")
            events = read_trace(folder / "traces" / (trial.run_id + ".jsonl"))
            edits = successful_edits(events)
            for step in steps:
                prefix = [(s, call) for s, call in edits if s <= step]
                require(step == 0 or (prefix and prefix[-1][0] == step), "没有对应的代码版本")
                with SandboxWorkspace(tasks[key].repo_path, mode="docker") as box:
                    dest = box.root / "offline_cases.py"
                    require(not dest.exists() and not (box.root / "hidden_tests").exists(), "验收环境异常")
                    await apply_edits(box, prefix, variant)
                    shutil.copyfile(cases, dest)
                    label = f"test_{key[-2:]}_"
                    res = await box.run_pytest(["-vv", "--tb=no", "--color=no", dest.name, "-k", label],
                                               timeout_sec=60)
                    require(not res.timed_out and res.exit_code in (0, 1), "诊断工具异常")
                    marks = dict(re.findall(r"offline_cases\.py::(" + label + r"\w+)\s+(PASSED|FAILED)", res.stdout))
                    expected = set(re.findall(r"def (" + label + r"\w+)\(", cases.read_text(encoding="utf8")))
                    require(marks and marks.keys() == expected, "缺少诊断结果")
                    print(key, variant, step, marks, flush=True)
                    out.append(dict(task=key, variant=variant, step=step,
                                    results={k: v == "PASSED" for k, v in marks.items()}))
    return dict(verification_sha256=meta["verification_sha256"],
                cases_sha256=hashlib.sha256(cases.read_bytes().replace(b"\r\n", b"\n")).hexdigest(), trials=out)


async def check(source, patch, target, pids, *, prefix):
    with SandboxWorkspace(source, mode="docker") as box:
        require(not (box.root / "hidden_tests").exists(), "隐藏测试不应出现在环境实验中")
        if patch:
            inspect_patch(box.root, patch, write=True)
        if prefix:
            await apply_edits(box, prefix, "ark-compact")
        # 两个配额都使用同一镜像、命令与文件。只在指定的上游并发测试调整进程数。
        require(pids == 64 or (pids == 128 and target == CONCURRENT), "意外配额")
        command = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
        if target != ".":
            command.append(target)
        result = await run_command_in_docker(command, cwd=box.root, image=box.docker_image,
                                             limits=DockerSandboxLimits(pids_limit=pids), timeout_sec=90)
        output = result.stdout + "\n" + result.stderr
        counts = {key: int(count) for count, key in re.findall(r"(\d+) (passed|failed|errors?)\b", output)}
        if result.timed_out:
            verdict = "timeout"
        elif result.exit_code == 0 and counts.get("passed"):
            verdict = "passed"
        elif "RuntimeError: can't start new thread" in output:
            verdict = "thread_limit"
        elif "ModuleNotFoundError: No module named 'pretend'" in output:
            verdict = "missing_pretend"
        elif result.exit_code == 1 and counts.get("failed"):
            verdict = "failed"
        else:
            raise ValueError(f"需核查 {target} 的结果，退出码为 {result.exit_code}")
        return dict(target=target, pids=pids, exit=result.exit_code, verdict=verdict, counts=counts)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--diagnose-retention", type=Path, help="运行独立的事后行为探针，不计入原成绩")
    args = parser.parse_args()
    meta = json.loads((args.run / "probe.json").read_text(encoding="utf8"))
    tasks = {t.task_id: t for t in load_benchmark_tasks(args.suite) if t.task_id in CASES}
    require(meta == manifest(args.suite, tasks), "实验批次不符")
    if args.diagnose_retention:
        data = await diagnose(args.suite, args.run, args.diagnose_retention, meta)
        if args.output.exists():
            require(json.loads(args.output.read_text(encoding="utf8")) == data, "事后诊断结果不同")
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            write_json(args.output, data)
        return
    trials = {t["variant"]: TrialResult.model_validate(t) for t in rows(args.run / "trials.jsonl")}
    tests = []
    for task, (variants, targets) in CASES.items():
        for variant in variants:
            patch = None
            prefix = []
            if variant != "baseline":
                t = trials[variant]
                require(t.task_id == task and Path(t.run_id).name == t.run_id, "补丁错位")
                if variant == "ark-compact":
                    # 仅第 10 步的状态对应第 13、16、18 步上游自测。第 25 步改回原文件。
                    stream = read_trace(args.run / "traces" / (t.run_id + ".jsonl"))
                    edits = successful_edits(stream)
                    require([i for i, _ in edits] == [10, 25] and not t.patch_path, "编辑序列有变")
                    prefix = edits[:1]
                else:
                    require(t.patch_path, "缺少待回放补丁")
                    patch = args.run / "traces" / "patches" / (t.run_id + ".patch")
            for target in targets:
                for pids in ((64, 128) if target == CONCURRENT else (64,)):
                    result = await check(tasks[task].repo_path, patch, target, pids, prefix=prefix)
                    if target == "." and not prefix:
                        expected = "failed" if not patch or not trials[variant].public_passed else "passed"
                        require(result["verdict"] == expected, "默认验收未与原记录对齐")
                    tests.append(dict(task=task, variant=variant,
                                      at_step=prefix[-1][0] if prefix else None, **result))
                    print(task, variant, target, pids, result["verdict"], flush=True)
    payload = dict(code_sha256=meta["code_sha256"], verification_sha256=meta["verification_sha256"],
                   checks=tests)
    if args.output.exists():
        require(json.loads(args.output.read_text(encoding="utf8")) == payload, "与已有环境复验不同")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.output, payload)


if __name__ == "__main__":
    asyncio.run(main())
