"""只对一条已出现的 Qwen 空回复做协议定位，最多三个模型轮次，不计入任务通过率。"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from filelock import FileLock

from agent_harness.config import AgentConfig
from agent_harness.evals.runner import run_single_trial
from agent_harness.trace import read_trace
from scripts.closeout_study import (
    ARMS, CNY_CAP, COMMON_SETTINGS, MAX_OUTPUT, MODELS, SECONDARY, TOKEN_CAP, PairedModel, fingerprint,
    spend, without_durations,
)
from scripts.closeout_suite import OUT, load_tasks
from scripts.paid_probe import append, rows
from scripts.study import code_hash
from scripts.study_report import require, write_json

TASK = "task_real_11"
STEPS = 3


def initial_key(root: Path):
    cohort = root / "qwen"
    trial = next(t for t in rows(cohort / "trials.jsonl") if t["task_id"] == TASK and t["variant"] == "baseline")
    key = next(c["key"] for c in rows(cohort / "requests.jsonl") if c["run"] == trial["run_id"] and c["step"] == 1)
    raw = json.loads((cohort / "responses" / (key + ".json")).read_text(encoding="utf8"))
    require(not raw["content"] and not raw["tool_calls"], "必须使用确实出现空回复的请求")
    return key


class ProtocolProbe(PairedModel):
    def __init__(self, config, out, run_id, prior, initial):
        super().__init__(config, out, TASK, run_id, prior)
        self.initial = initial
        # 限定到本诊断实例的 HTTPX 事件钩子。回调不读取请求头，不保存响应正文。
        self._client._client.event_hooks["response"].append(self.observe)

    async def observe(self, response):
        if not response.is_success:
            return
        await response.aread()
        payload = response.json()
        choice = payload["choices"][0]
        message = choice["message"]
        body = message.get("content")
        append(self.out / "transport.jsonl", dict(
            step=self.step + 1, model=payload["model"], finish=choice.get("finish_reason"),
            content_type=type(body).__name__, content_chars=len(body) if isinstance(body, str) else None,
            tool_count=len(message.get("tool_calls") or ()), legacy_function=bool(message.get("function_call")),
            has_reasoning=bool(message.get("reasoning_content")),
            completion_tokens=payload["usage"]["completion_tokens"],
        ))

    async def chat(self, messages, tools):
        if not self.step:
            key = fingerprint(["", TASK, self.config.model, self.config.temperature, MAX_OUTPUT,
                               "instruct", without_durations(messages), tools])
            require(key == self.initial, "首次请求与原试次不同，拒绝付费")
        require(self.step < STEPS, "超过独立诊断的步骤上限")
        return await super().chat(messages, tools)


def report(root):
    out = root / "protocol"
    events = read_trace(next((out / "traces").glob("*.jsonl")))
    requests = rows(out / "requests.jsonl")
    transport = rows(out / "transport.jsonl")
    replies = [e for e in events if e.event_type == "llm_response"]
    require(0 < len(requests) == len(transport) == len(replies) <= STEPS, "接口观察条数异常")
    require(requests[0]["key"] == initial_key(root), "首次请求不一致")
    for item, req, event in zip(transport, requests, replies):
        require(req["step"] == event.step == item["step"] and item["model"] == MODELS[SECONDARY],
                "接口返回与运行轨迹错位")
        require(event.payload["usage"]["completion_tokens"] == item["completion_tokens"], "用量不符")
        item["normalized_empty"] = not event.payload["content_preview"] and not event.payload["tool_call_count"]
    costs = [spend(p) for p in (root, root / "qwen", out)]
    require(sum(c["tokens"] for c in costs) <= TOKEN_CAP and sum(c["cny"] for c in costs) <= CNY_CAP,
            "超过总额度")
    return dict(initial=requests[0]["key"], transport=transport, cost=costs[-1],
                runtime=json.loads((out / "experiment.json").read_text(encoding="utf8"))["runtime"],
                invalid=[e.step for e in events if e.event_type == "invalid_submission"],
                submissions=[e.step for e in events if e.event_type == "verifier_check"],
                stop=events[-1].payload["stop_reason"])


async def probe(root):
    out = root / "protocol"
    cohort = root / "qwen"
    with FileLock(str(root / "closeout.lock"), timeout=0):
        previous = json.loads((cohort / "manifest.json").read_text(encoding="utf8"))
        require(len(rows(cohort / "trials.jsonl")) == len(previous["schedule"]), "先完成对照")
        require(not any((p / "pending.json").exists() for p in [root, cohort, out]), "有未确认请求")
        initial = initial_key(root)
        task = load_tasks(root)[TASK]
        prior = rows(root / "calls.jsonl") + rows(cohort / "calls.jsonl")
        profile = AgentConfig.from_env(provider=SECONDARY).active_profile
        require(profile.has_api_key, "硅基流动密钥未设置")
        config = AgentConfig(provider=SECONDARY, profiles={SECONDARY: profile}, closeout=ARMS["baseline"],
                             trace_dir=out / "traces", **dict(COMMON_SETTINGS, max_steps=STEPS))
        out.mkdir(exist_ok=True)
        (out / "responses").mkdir(exist_ok=True)
        write_json(out / "experiment.json", dict(runtime=code_hash(), initial=initial))
        trial = await run_single_trial(
            eval_id="protocol", variant="baseline", trial_index=1, config=config, task=task,
            llm_factory=lambda cfg: ProtocolProbe(cfg, out, f"protocol-baseline-{TASK}-t1", prior, initial))
        require(not trial.error, "探测异常，详见本地轨迹")
        print("Protocol probe complete", spend(out))


async def replay_first(root):
    """只重放分叉前的真实首轮。校验请求摘要，缓存不命中就退出，不构造 API 客户端。"""
    key = initial_key(root)
    task = load_tasks(root)[TASK]
    records = []
    for origin in ("qwen", "protocol"):
        source = root / origin
        first = next(c for c in rows(source / "calls.jsonl") if c["key"] == key and not c.get("error"))
        with TemporaryDirectory(dir=root, prefix="first-replay-") as folder:
            box = Path(folder)
            (box / "responses").mkdir()
            append(box / "calls.jsonl", first)
            cached = Path("responses") / (key + ".json")
            shutil.copyfile(source / cached, box / cached)
            cfg = AgentConfig(provider=SECONDARY, trace_dir=box / "traces", closeout=ARMS["baseline"],
                              **dict(COMMON_SETTINGS, max_steps=1))
            trial = await run_single_trial(
                eval_id="first", variant=origin, trial_index=1, config=cfg, task=task,
                llm_factory=lambda c: PairedModel(c, box, TASK, f"first-{origin}-{TASK}-t1", [], cache_only=True))
            require(not trial.error and trial.steps_used == 1 and trial.total_tokens == first["total_tokens"],
                    "原始首轮无法精确回放")
            events = read_trace(trial.trace_path)
            invalid = [e.payload["reason"] for e in events if e.event_type == "invalid_submission"]
            tools = [e.payload["name"] for e in events if e.event_type == "tool_result" and e.payload["ok"]]
            submissions = sum(e.event_type == "verifier_check" for e in events)
            require(not submissions and trial.stop_reason == "max_steps", "错误接受交卷")
            require((origin == "qwen" and invalid == ["empty"] and not tools)
                    or (origin == "protocol" and not invalid and tools), "首轮判定与接口记录不一致")
            records.append(dict(source=origin, response_digest=first["digest"], invalid=invalid,
                                executed=tools, submission_checks=submissions, stop=trial.stop_reason))
    return dict(initial=key, runtime=code_hash(), records=records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=OUT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--run", action="store_true", help="只调用硅基流动，沿用本轮总预算")
    mode.add_argument("--replay-first", action="store_true", help="断网重放同一请求的两份真实首轮响应")
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    if args.run:
        asyncio.run(probe(args.root))
    result = asyncio.run(replay_first(args.root)) if args.replay_first else report(args.root)
    if args.export:
        if not args.export.exists():
            write_json(args.export, result)
        require(json.loads(args.export.read_text(encoding="utf8")) == result, "接口诊断记录不一致")
    print(result)


if __name__ == "__main__":
    main()
