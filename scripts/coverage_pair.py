"""同题配对，仅切换 early_coverage。默认只核验设置，显式 --run 才访问方舟。"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path

from filelock import FileLock

from agent_harness.closeout import CloseoutConfig
from agent_harness.config import AgentConfig
from agent_harness.evals.runner import TrialResult, run_single_trial
from scripts.closeout_audit import audit_trace
from scripts.closeout_study import COMMON_SETTINGS, MAX_OUTPUT, MODEL, PROVIDER, PairedModel, spend
from scripts.closeout_suite import load_tasks, prepare_suite
from scripts.paid_probe import append, rows
from scripts.study import code_hash
from scripts.study_report import require, write_json

OUT = Path("runs/coverage-1215")
ORDER = ("02", "07", "12", "03", "18", "05", "09", "20", "17", "04")
TASKS = tuple(sorted(f"task_real_{n}" for n in ORDER))
TOKEN_CAP, CNY_CAP = 1_600_000, 0.55
SETTINGS = dict(COMMON_SETTINGS, max_tool_output_chars=4000, protect_unique_read_files=2,
                retain_observation_chars=0, keep_recent_tool_messages=2)
ARMS = {"B": CloseoutConfig(coverage=True),
        "early": CloseoutConfig(coverage=True, early_coverage=True)}


def schedule():
    for i, n in enumerate(ORDER):
        for arm in (("B", "early") if i % 2 == 0 else ("early", "B")):
            yield f"task_real_{n}", arm


def design(root):
    fixtures = json.loads((root / "suite.json").read_text(encoding="utf8"))
    require(tuple(fixtures["tasks"]) == TASKS, "预检题集不一致")
    for sample in fixtures["tasks"].values():
        require(not sample["original"]["public"] and sample["reference"]["public"]
                and sample["reference"]["hidden"]
                and "failed" in sample["original"]["requirements"].values()
                and set(sample["reference"]["requirements"].values()) == {"verified"}, "预检未通过")
    files = [Path(__file__), Path("scripts/closeout_study.py"), Path("scripts/paid_probe.py")]
    return dict(provider=PROVIDER.value, model=MODEL, suite=fixtures["sha256"], runtime=code_hash(),
                drivers={f.name: sha256(f.read_bytes()).hexdigest() for f in files},
                token_cap=TOKEN_CAP, cny_cap=CNY_CAP, max_output=MAX_OUTPUT, thinking=False,
                tasks=list(TASKS), schedule=[list(pair) for pair in schedule()], settings=SETTINGS,
                arms={name: opt.model_dump(mode="json") for name, opt in ARMS.items()},
                primary=["public_and_hidden_passed", "completed_and_passed"],
                pairing="Require matching input chain through first successful edit, no excluded tasks")


def read_trials(root):
    trials = [TrialResult.model_validate(r) for r in rows(root / "trials.jsonl")]
    require([(t.task_id, t.variant) for t in trials] == list(schedule())[:len(trials)], "轨迹顺序错误或重复")
    return trials


def prefix(events, chain):
    first = next((e.step for e in events if e.event_type == "revision_changed"), None)
    return chain[:first] if first else chain


def verify_config(meta, trial, task, root):
    events, actual, chain = audit_trace(root, meta, trial, task, arms=ARMS)
    start = next(e.payload for e in events if e.event_type == "run_started")
    for name in ("sandbox_mode", "edit_feedback", "retain_observation_chars", "keep_recent_tool_messages",
                 "retrieval", "skills", "explore"):
        require(start[name] == SETTINGS[name], f"固定参数变化 {name}")
    return events, actual, chain


async def experiment(root):
    tasks = load_tasks(root, task_ids=TASKS)
    with FileLock(str(root / "pair.lock"), timeout=0):
        require(not (root / "pending.json").exists(), "有未确认的付费请求，不能自动重发")
        lock = root / "manifest.json"
        meta = design(root)
        if not lock.exists():
            write_json(lock, meta)
        require(json.loads(lock.read_text(encoding="utf8")) == meta, "协议、运行代码或任务有变化")
        (root / "responses").mkdir(exist_ok=True)
        done = read_trials(root)
        profile = AgentConfig.from_env(provider=PROVIDER).active_profile
        require(profile.has_api_key and profile.model == MODEL, "方舟模型配置不可用")
        paired = {}
        for index, (task_id, arm) in enumerate(schedule()):
            task = tasks[task_id]
            forced = paired.get(task_id, [])
            if index < len(done):
                trial = done[index]
            else:
                cfg = AgentConfig(provider=PROVIDER, profiles={PROVIDER: profile}, closeout=ARMS[arm],
                                  trace_dir=root / "traces", **SETTINGS)
                attempt = 1
                while True:
                    batch = f"{root.name}-a{attempt}"
                    run_id = f"{batch}-{arm}-{task_id}-t1"
                    if not (cfg.trace_dir / (run_id + ".jsonl")).exists():
                        break
                    attempt += 1
                print("START", task_id, arm, "prefix", len(forced), flush=True)
                trial = await run_single_trial(
                    eval_id=batch, variant=arm, trial_index=1, task=task, config=cfg,
                    llm_factory=lambda c: PairedModel(c, root, task_id, run_id, [],
                                                       token_cap=TOKEN_CAP, cny_cap=CNY_CAP,
                                                       required_prefix=forced))
                require(trial.run_id == run_id, "运行编号不符")
                if trial.error or trial.patch_error or trial.verifier_reason not in {
                    "pytest_failed", "pytest_error", "public_and_hidden_passed", "hidden_tests_failed"
                }:
                    append(root / "errors.jsonl", trial.model_dump(mode="json"))
                    print("STOP", task_id, arm, trial.verifier_reason, spend(root), flush=True)
                    raise RuntimeError("基础设施或交付异常未计入得分，请先检查本地记录")
            events, _, chain = verify_config(meta, trial, task, root)
            matched = prefix(events, chain)
            if forced:
                require(matched == forced, "首次有效修改的模型输入不一致")
            else:
                paired[task_id] = matched
            if index >= len(done):
                append(root / "trials.jsonl", trial.model_dump(mode="json"))
                print("DONE", task_id, arm, trial.stop_reason, trial.verifier_reason, trial.steps_used,
                      "logical", trial.total_tokens, spend(root), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare", action="store_true", help="离线预检十道公开题与上游修复")
    modes.add_argument("--run", action="store_true", help="按固定预算执行配对实验")
    args = parser.parse_args()
    if args.prepare:
        asyncio.run(prepare_suite(args.out, task_ids=TASKS))
    elif args.run:
        asyncio.run(experiment(args.out))
    else:
        load_tasks(args.out, task_ids=TASKS)
        print(json.dumps(design(args.out), ensure_ascii=False, indent=2))
        print("Verified", len(read_trials(args.out)), spend(args.out))


if __name__ == "__main__":
    main()
