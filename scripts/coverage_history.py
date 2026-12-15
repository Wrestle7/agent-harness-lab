"""用前三题的原始 B 组请求做补充验证。先全程离线重放 B，严格匹配才可以另跑提前检查。"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile

from filelock import FileLock

from agent_harness.config import AgentConfig
from agent_harness.evals.runner import TrialResult, run_single_trial
from scripts.closeout_audit import audit_trace, verify_export as verify_original
from scripts.closeout_study import COMMON_SETTINGS, MAX_OUTPUT, MODEL, PROVIDER, PairedModel, fingerprint
from scripts.closeout_suite import OUT as SOURCE, TASKS, load_tasks
from scripts.coverage_pair import ARMS, CNY_CAP, OUT, TOKEN_CAP, prefix, read_trials, schedule
from scripts.paid_probe import append, rows
from scripts.study import code_hash
from scripts.study_report import require, write_json

ROOT = OUT / "history-replay"
ARCHIVE = Path("benchmarks_real/results/20261215-closeout/ark.json")


def original():
    old = json.loads(ARCHIVE.read_text(encoding="utf8"))
    verify_original(old)
    m = old["design"]
    require(m["model"] == MODEL and m["settings"] == COMMON_SETTINGS and m["provider"] == PROVIDER.value
            and m["max_output"] == MAX_OUTPUT and m["thinking"] is False, "原始 B 组协议不相同")
    return {r["trial"]["task_id"]: r for r in old["entries"] if r["trial"]["variant"] == "B"}


def design():
    old = json.loads((SOURCE / "suite.json").read_text(encoding="utf8"))
    return dict(provider=PROVIDER.value, model=MODEL, suite=old["sha256"], runtime=code_hash(),
                drivers={f.name: sha256(f.read_bytes()).hexdigest()
                         for f in (Path(__file__), Path("scripts/closeout_study.py"), Path("scripts/paid_probe.py"))},
                archive=sha256(ARCHIVE.read_bytes()).hexdigest(), settings=COMMON_SETTINGS,
                schedule=[[t, a] for a in ARMS for t in TASKS], tasks=list(TASKS),
                arms={k: v.model_dump(mode="json") for k, v in ARMS.items()},
                thinking=False, max_output=MAX_OUTPUT, token_cap=TOKEN_CAP, cny_cap=CNY_CAP)


def import_responses(prior):
    keys = [key for e in prior.values() for key in e["request_chain"]]
    source = {c["key"]: c for c in rows(SOURCE / "calls.jsonl") if not c.get("error")}
    cached = {c["key"]: c for c in rows(ROOT / "calls.jsonl") if c.get("historical")}
    (ROOT / "responses").mkdir(exist_ok=True)
    for key in keys:
        rel = Path("responses") / (key + ".json")
        call = dict(source[key], historical=True)
        # 归档早于按 provider 限速的字段。只从原模型和原试次补出分类，不伪造请求时间。
        require(call["served_model"] == MODEL and call["run"].startswith(SOURCE.name + "-"), "来源异常")
        call.setdefault("variant", PROVIDER.value + "-" + call["run"])
        if not (ROOT / rel).exists():
            copyfile(SOURCE / rel, ROOT / rel)
        require(fingerprint(json.loads((ROOT / rel).read_text(encoding="utf8"))) == call["digest"],
                "历史响应不匹配")
        if key not in cached:
            append(ROOT / "calls.jsonl", call)
        else:
            require(cached[key] == call, "导入账本不相同")


async def run(paid=False):
    require(len(read_trials(OUT)) == len(list(schedule())) and not (OUT / "pending.json").exists(),
            "先完成主实验并结算用量")
    tasks, prior = load_tasks(SOURCE), original()
    ROOT.mkdir(exist_ok=True)
    with FileLock(str(ROOT / "pair.lock"), timeout=0):
        require(not (ROOT / "pending.json").exists(), "存在未结算的请求")
        meta = design()
        lock = ROOT / "manifest.json"
        if not lock.exists():
            write_json(lock, meta)
        require(json.loads(lock.read_text(encoding="utf8")) == meta, "补充实验配置变化")
        import_responses(prior)
        done = [TrialResult.model_validate(t) for t in rows(ROOT / "trials.jsonl")]
        require(meta["schedule"][:len(done)] == [[t.task_id, t.variant] for t in done], "顺序异常")
        if paid:
            require(len(done) >= len(TASKS), "先用 --replay 离线完整复现三道 B 组")
        common = rows(OUT / "calls.jsonl")
        forced = {}
        for i, (task, arm) in enumerate(meta["schedule"]):
            baseline = arm == "B"
            if not baseline and not paid:
                break
            old = prior[task]
            chain = old["request_chain"] if baseline else forced[task]
            if i < len(done):
                t = done[i]
            else:
                profiles = {}
                if not baseline:
                    profile = AgentConfig.from_env(provider=PROVIDER).active_profile
                    require(profile.has_api_key and profile.model == MODEL, "方舟配置异常")
                    profiles = {"profiles": {PROVIDER: profile}}
                cfg = AgentConfig(provider=PROVIDER, closeout=ARMS[arm], trace_dir=ROOT / "traces",
                                  **profiles, **COMMON_SETTINGS)
                attempt = 1
                while True:
                    batch = f"coverage-history-a{attempt}"
                    key = f"{batch}-{arm}-{task}-t1"
                    if not (cfg.trace_dir / (key + ".jsonl")).exists():
                        break
                    attempt += 1
                print("START", task, arm, "required", len(chain), flush=True)
                # 将主实验和旧缓存都计入预留，实际新增用量只统计本轮独立请求。
                t = await run_single_trial(
                    eval_id=batch, variant=arm, trial_index=1, task=tasks[task], config=cfg,
                    llm_factory=lambda c: PairedModel(c, ROOT, task, key, common, cache_only=baseline,
                                                       token_cap=TOKEN_CAP, cny_cap=CNY_CAP, required_prefix=chain))
                require(t.run_id == key and not t.error and not t.patch_error,
                        f"{task} {arm} 轨迹异常，请检查 {key} 的本地记录")
            events, new, used = audit_trace(ROOT, meta, t, tasks[task], arms=ARMS)
            if baseline:
                require(used == chain and not new and t.stop_reason == old["trial"]["stop_reason"]
                        and t.verifier_reason == old["trial"]["verifier_reason"], "B 未能完整复现")
                forced[task] = prefix(events, used)
            else:
                require(prefix(events, used) == chain, "首次编辑分叉")
            if i >= len(done):
                append(ROOT / "trials.jsonl", t.model_dump(mode="json"))
            print("verified", task, arm, t.stop_reason, t.verifier_reason, "new", new, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", action="store_true", help="仅离线复验 B 组")
    mode.add_argument("--run", action="store_true", help="只对提前检查组分叉后的请求付费")
    asyncio.run(run(parser.parse_args().run))
