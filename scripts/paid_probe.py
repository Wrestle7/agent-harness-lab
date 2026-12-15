"""两个付费模型的固定小样本。check / replay 离线，smoke / compare 才调用 API。"""
import argparse
import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

from filelock import FileLock
from openai import APIStatusError, RateLimitError

from agent_harness.config import AgentConfig, LLMProvider
from agent_harness.evals.runner import TrialResult, load_benchmark_tasks, run_single_trial
from agent_harness.loop import PytestCompletionVerifier
from agent_harness.loop.llm import OpenAICompatibleLLMClient
from agent_harness.sandbox import SandboxWorkspace, check_docker_available
from agent_harness.trace import read_trace
from scripts.probe_recovery import ReadOnlyPrefix
from scripts.real_suite import replay
from scripts.study import code_hash
from scripts.study_report import detail, write_json

OUT = Path("runs/paid-probe-1214")
PROVIDERS = (LLMProvider.ARK, LLMProvider.SILICONFLOW)
LIMIT_TOKENS, LIMIT_CNY = 3_000_000, 3.0
MAX_INPUT, MAX_OUTPUT = 262_144, 2_048
COMMON = dict(max_steps=25, temperature=0.0, enable_plan_tool=True, enable_memory=False,
              enable_observation_masking=True, keep_recent_tool_messages=2,
              protect_unique_read_files=6, max_tool_output_chars=8000, edit_feedback="preview",
              progress_reminder=True, retain_observation_chars=64_000)
ARMS = {
    "smoke": ("task_real_06", {}),
    "reminder-off": ("task_real_17", {"progress_reminder": False}),
    "reminder-on": ("task_real_17", {"progress_reminder": True}),
    "compact": ("task_real_19", {"retain_observation_chars": 0}),
    "retain": ("task_real_19", {"retain_observation_chars": 64_000}),
}


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()] if path.exists() else []


def append(path, record):
    with path.open("a", encoding="utf8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def check_budget(calls, config):
    """每次发送前预留完整窗口和最高输出，未能结算的调用按最坏情况占用预算。"""
    reserve = config.estimate_cost_cny(MAX_INPUT, MAX_OUTPUT)
    if reserve is None:
        raise ValueError("未定价模型")
    total = sum(c["total_tokens"] for c in calls)
    cny = sum(c["cost_cny"] for c in calls)
    if total + MAX_INPUT + MAX_OUTPUT > LIMIT_TOKENS or cny + reserve > LIMIT_CNY:
        raise RuntimeError("本轮预算不足以预留下一次请求")
    return reserve


def pacing_delay(calls, provider, now):
    """本批次主动削峰。窗口、间隔和预留均为本地策略，不作为服务商配额声明。"""
    recent = [c for c in calls if c["variant"].startswith(provider.value + "-")
              and "finished_at" in c and c["finished_at"] > now - 62]
    wait = max([0.0] + [c.get("not_before", 0) - now for c in calls
                        if c["variant"].startswith(provider.value + "-")])
    if provider == LLMProvider.SILICONFLOW and recent:
        wait = max(wait, recent[-1]["finished_at"] + 5 - now)
        # 最近一次上下文 + 新工具结果的余量。实际硬预算仍按整窗预留。
        used = sum(c["total_tokens"] for c in recent)
        projected = recent[-1].get("prompt_tokens", 0) + MAX_OUTPUT + 8000
        for c in recent:
            if used + projected <= 100_000:
                break
            wait = max(wait, c["finished_at"] + 62 - now)
            used -= c["total_tokens"]
    return wait


class MeteredClient(OpenAICompatibleLLMClient):
    def __init__(self, config, variant, prefix=None):
        super().__init__(config, max_output_tokens=MAX_OUTPUT, request_timeout_sec=120.0)
        self.variant = variant
        self.prefix = prefix
        self.waited = 0.0

    async def chat(self, messages, tools):
        if self.prefix and not self.prefix.verified:
            previous = self.prefix.next_response()
            if previous is not None:
                return previous
            append(OUT / "recovered.jsonl", dict(
                variant=self.variant, source=self.prefix.old.stem, target=self.prefix.new.stem,
                reused=len(self.prefix.entries), recorded_previews=self.prefix.preview_count,
                reused_tokens=sum(r.usage.total_tokens for r in self.prefix.entries),
                events_checked=len(self.prefix.source)))
        # 全批串行。中断时保留 pending，避免未记账调用被自动重发。
        journal, pending = OUT / "calls.jsonl", OUT / "pending.json"
        calls = rows(journal)
        reserve = check_budget(calls, self.config)
        delay = pacing_delay(calls, self.config.provider, time.time())
        if delay > 0:
            print(self.variant, "限速等待", round(delay, 1), "秒", flush=True)
            await asyncio.sleep(delay)
            self.waited += delay
        entry = dict(variant=self.variant, total_tokens=MAX_INPUT + MAX_OUTPUT, cost_cny=reserve)
        write_json(pending, entry)
        try:
            response = await super().chat(messages, tools)
            usage = response.usage
            if (not usage.prompt_tokens or usage.cost_cny is None
                    or usage.total_tokens != usage.prompt_tokens + usage.completion_tokens):
                raise ValueError("usage")
        except Exception as exc:
            # 避免 SDK 原始报错进入 trace。拒绝类 4xx 未生成内容，其他错误保留整窗预估。
            error = type(exc).__name__
            if isinstance(exc, APIStatusError):
                error = f"HTTP {exc.status_code}"
                if exc.status_code in {400, 401, 402, 403, 404, 422, 429}:
                    entry.update(total_tokens=0, cost_cny=0)
                if exc.status_code == 429:
                    header = exc.response.headers.get("retry-after", "")
                    delay = int(header) if header.isdigit() and len(header) < 5 else 65
                    entry["not_before"] = time.time() + max(1, delay)
            append(journal, dict(**entry, error=error))
            pending.unlink()
            if isinstance(exc, APIStatusError) and exc.status_code == 429:
                # 保留限流分类，仍由 AgentLoop 限制重试次数，不记录原始错误正文。
                raise RateLimitError(error, response=exc.response, body=None) from None
            raise RuntimeError(error) from None
        append(journal, dict(variant=self.variant, **usage.model_dump(), finish=response.finish_reason,
                             finished_at=time.time(), wait_sec=round(self.waited, 3)))
        self.waited = 0.0
        pending.unlink()
        return response


async def preflight(tasks):
    for key, task in tasks.items():
        with SandboxWorkspace(task.repo_path, mode="docker") as box:
            if (box.root / "hidden_tests").exists() or (box.root / ".git").exists():
                raise RuntimeError(f"{key} 未隔离")
            red = await PytestCompletionVerifier(box, timeout_sec=60).verify()
            if (red.reason != "pytest_failed" or "1 failed, 1 passed" not in red.output
                    or "test_public.py::test_target" not in red.output):
                raise RuntimeError(f"{key} 公开基线与预期不符 {red.reason}")
            print(key, "目标用例失败，回归通过，隐藏测试已隔离", flush=True)


def manifest(suite, tasks):
    verification = suite.parent / "verification.jsonl"
    verified = {r["id"] for r in rows(verification) if r["target"] == "fail_to_pass"
                and r["holdout"] == "public_and_hidden_passed" and r["sandbox"] == "docker"}
    if not tasks.keys() <= verified:
        raise ValueError("缺少 Docker 参考补丁验证")
    return dict(suite=suite.resolve().as_posix(), code_sha256=code_hash(),
                verification_sha256=hashlib.sha256(verification.read_bytes()).hexdigest(),
                tasks={k: hashlib.sha256(t.prompt.encode()).hexdigest() for k, t in tasks.items()},
                models={p.value: AgentConfig(provider=p).model for p in PROVIDERS},
                max_tokens=LIMIT_TOKENS, max_cny=LIMIT_CNY, max_output=MAX_OUTPUT,
                arms={f"{p}-{a}": {**COMMON, **settings} for p in PROVIDERS
                      for a, (_, settings) in ARMS.items()})


async def run_arm(raw, arm, tasks, meta, *, recover_readonly=False):
    variant = f"{raw.provider}-{arm}"
    history = [r for r in rows(OUT / "trials.jsonl") if r["variant"] == variant]
    if history:
        return TrialResult.model_validate(history[0])
    calls = rows(OUT / "calls.jsonl")
    check_budget(calls, raw)
    config = AgentConfig(provider=raw.provider, profiles=raw.profiles, sandbox_mode="docker",
                         trace_dir=OUT / "traces", **meta["arms"][variant])
    task = tasks[ARMS[arm][0]]
    # 访问被拒后重新配置密钥时，保留上次错误轨迹，不向同一条 trace 追加第二个开始事件。
    errors = [r for r in rows(OUT / "errors.jsonl") if r["variant"] == variant]
    prior = len(errors)
    batch = f"{OUT.name}-retry{prior}" if prior else OUT.name
    attempt = [c for c in calls if c["variant"] == variant]
    prefix = None
    if any(c["total_tokens"] > 0 for c in attempt):
        if not recover_readonly or not errors:
            raise RuntimeError(f"{variant} 已有未完成的扣费调用，停止重复请求")
        source = errors[-1]["run_id"]
        if Path(source).name != source or errors[-1]["task_id"] != task.task_id:
            raise ValueError("原任务不匹配")
        new_id = f"{batch}-{variant}-{task.task_id}-t1"
        reserve = check_budget(calls, raw)
        prefix = ReadOnlyPrefix(config.trace_dir / (source + ".jsonl"),
                                config.trace_dir / (new_id + ".jsonl"), attempt,
                                timeout_reserve=(MAX_INPUT + MAX_OUTPUT, reserve))
    print(variant, task.task_id, "开始", flush=True)
    trial = await run_single_trial(eval_id=batch, variant=variant, config=config, task=task,
                                   trial_index=1, llm_factory=lambda cfg: MeteredClient(cfg, variant, prefix))
    if trial.error or trial.patch_error:
        append(OUT / "errors.jsonl", trial.model_dump(mode="json"))
        raise RuntimeError(f"{variant} 中止，检查 errors.jsonl")
    append(OUT / "trials.jsonl", trial.model_dump(mode="json"))
    return trial


def report(trial, meta, provider, *, run=OUT):
    stats = detail(run, trial, {**meta, "model": meta["models"][provider]})
    calls = [c for c in rows(run / "calls.jsonl") if c["variant"] == trial.variant and "error" not in c]
    events = read_trace(run / "traces" / (trial.run_id + ".jsonl"))
    if [c["total_tokens"] for c in calls] != [e.payload["usage"]["total_tokens"] for e in events
                                              if e.event_type == "llm_response"]:
        raise ValueError("请求清单与 Trace 不一致")
    stats.update(run_id=trial.run_id, stop=trial.stop_reason, hidden=trial.hidden_passed,
                 prompt=trial.prompt_tokens, requested_model=meta["models"][provider],
                 cached=sum(c["cached_prompt_tokens"] for c in calls),
                 cost_cny=round(sum(c["cost_cny"] for c in calls), 8),
                 served_models=sorted({c["served_model"] or "unknown" for c in calls}),
                 masked_steps=sum(e.event_type == "context_masked" for e in events))
    return stats


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path)
    parser.add_argument("--phase", required=True, choices=["check", "smoke", "compare", "replay"])
    parser.add_argument("--provider", choices=PROVIDERS)
    parser.add_argument("--recover-readonly", action="store_true", help="仅复用已核对且没有文件副作用的响应")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    with FileLock(OUT / "probe.lock", timeout=0):
        ready = check_docker_available(AgentConfig().docker_image)
        if not ready.ready:
            parser.error(ready.detail)
        if args.phase == "replay":
            return await replay(args.suite, OUT)
        pool = {t.task_id: t for t in load_benchmark_tasks(args.suite)}
        tasks = {key: pool[key] for key, _ in ARMS.values()}
        meta = manifest(args.suite, tasks)
        path = OUT / "probe.json"
        if path.exists() and json.loads(path.read_text(encoding="utf8")) != meta:
            parser.error("代码、模型、试题或实验配置已变更，禁止混用批次")
        providers = [LLMProvider(args.provider)] if args.provider else PROVIDERS
        profiles = [AgentConfig.from_env(provider=p) for p in providers]
        if args.phase == "check":
            await preflight(tasks)
            if not path.exists():
                write_json(path, meta)
            for cfg in profiles:
                print(cfg.provider, cfg.model, "已配置" if cfg.has_api_key else "未配置")
            return
        if not path.exists() or (OUT / "pending.json").exists():
            parser.error("需先通过 check 且无未结算请求")
        for cfg in profiles:
            if not cfg.has_api_key:
                parser.error(f"缺少 {cfg.provider.value.upper()}_API_KEY")
        for cfg in profiles:
            for arm in ARMS:
                if arm == "smoke" and args.phase == "compare":
                    if not any(r["variant"] == f"{cfg.provider}-smoke" for r in rows(OUT / "trials.jsonl")):
                        parser.error("请先执行 smoke")
                trial = await run_arm(cfg, arm, tasks, meta, recover_readonly=args.recover_readonly)
                stats = report(trial, meta, cfg.provider)
                result = OUT / f"{trial.variant}.json"
                if not result.exists():
                    write_json(result, stats)
                elif json.loads(result.read_text(encoding="utf8")) != stats:
                    parser.error(f"{trial.variant} 的汇总与轨迹不符")
                print(json.dumps(stats, ensure_ascii=False), flush=True)
                if arm == "smoke":
                    if not stats["calls"]:
                        parser.error("未触发工具调用，停止该模型后续试验")
                    if args.phase == "smoke":
                        break


if __name__ == "__main__":
    asyncio.run(main())
