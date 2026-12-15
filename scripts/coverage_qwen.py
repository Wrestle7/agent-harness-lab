"""只向指定的 Qwen Instruct 发起配对测试。默认不联网，复用已预检的十题快照。"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path

from filelock import FileLock

from agent_harness.config import AgentConfig
from agent_harness.evals.runner import TrialResult, run_single_trial
from scripts.closeout_study import MODELS, SECONDARY, PairedModel, spend
from scripts.closeout_suite import load_tasks
from scripts.coverage_pair import ARMS, OUT, SETTINGS, TASKS, design as base_design, prefix, verify_config
from scripts.paid_probe import append, rows
from scripts.study_report import require, write_json

ROOT = OUT / "qwen"
ORDER = ("02", "03", "12", "07", "18", "05", "09", "20", "17", "04")
TOKEN_CAP, CNY_CAP = 1_350_000, 0.95


def schedule():
    return [[f"task_real_{n}", arm] for i, n in enumerate(ORDER)
            for arm in (("B", "early") if i % 2 == 0 else ("early", "B"))]


def design():
    meta = base_design(OUT)
    require(sorted(f"task_real_{n}" for n in ORDER) == list(TASKS), "与原十题不一致")
    meta.update(provider=SECONDARY.value, model=MODELS[SECONDARY], schedule=schedule(),
                token_cap=TOKEN_CAP, cny_cap=CNY_CAP)
    meta["drivers"][Path(__file__).name] = sha256(Path(__file__).read_bytes()).hexdigest()
    return meta


async def run(limit):
    tasks = load_tasks(OUT, task_ids=TASKS)
    ROOT.mkdir(exist_ok=True)
    with FileLock(str(ROOT / "pair.lock"), timeout=0):
        meta = design()
        lock = ROOT / "manifest.json"
        if not lock.exists():
            write_json(lock, meta)
        require(json.loads(lock.read_text(encoding="utf8")) == meta and not (ROOT / "pending.json").exists(),
                "实验发生变化或有未确认的请求")
        (ROOT / "responses").mkdir(exist_ok=True)
        done = [TrialResult.model_validate(t) for t in rows(ROOT / "trials.jsonl")]
        require([[t.task_id, t.variant] for t in done] == schedule()[:len(done)], "运行顺序不匹配")
        profile = AgentConfig.from_env(provider=SECONDARY).active_profile
        require(profile.has_api_key and profile.model == MODELS[SECONDARY], "需要硅基流动的指定 Qwen 配置")
        matched = {}
        for i, (task_id, arm) in enumerate(schedule()[:limit * 2]):
            task, forced = tasks[task_id], matched.get(task_id, [])
            if i < len(done):
                trial = done[i]
            else:
                cfg = AgentConfig(provider=SECONDARY, profiles={SECONDARY: profile}, closeout=ARMS[arm],
                                  trace_dir=ROOT / "traces", **SETTINGS)
                attempt = 1
                while True:
                    batch = f"coverage-qwen-a{attempt}"
                    key = f"{batch}-{arm}-{task_id}-t1"
                    if not (cfg.trace_dir / (key + ".jsonl")).exists():
                        break
                    attempt += 1
                print("START", task_id, arm, "prefix", len(forced), flush=True)
                trial = await run_single_trial(
                    eval_id=batch, variant=arm, trial_index=1, task=task, config=cfg,
                    llm_factory=lambda c: PairedModel(c, ROOT, task_id, key, [], token_cap=TOKEN_CAP,
                                                       cny_cap=CNY_CAP, required_prefix=forced))
                require(trial.run_id == key, "试次编号不一致")
                if trial.error or trial.patch_error or trial.verifier_reason not in {
                    "pytest_failed", "pytest_error", "public_and_hidden_passed", "hidden_tests_failed"
                }:
                    print("STOP", key, trial.verifier_reason, spend(ROOT), flush=True)
                    raise RuntimeError("本次异常未计入得分，请先检查本地记录")
            events, _, chain = verify_config(meta, trial, task, ROOT)
            first = prefix(events, chain)
            if forced:
                require(first == forced, "首次编辑前请求不一致")
            else:
                matched[task_id] = first
            if i >= len(done):
                append(ROOT / "trials.jsonl", trial.model_dump(mode="json"))
                print("DONE", task_id, arm, trial.steps_used, trial.stop_reason, trial.verifier_reason,
                      spend(ROOT), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--pairs", type=int, choices=range(1, len(ORDER) + 1), default=len(ORDER))
    args = parser.parse_args()
    if args.run:
        asyncio.run(run(args.pairs))
    else:
        print(design(), spend(ROOT))
