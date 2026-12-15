"""等预算六组与 Qwen 双组复验。只有显式 --run 才会发起付费请求。"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import re
import time

from filelock import FileLock
from openai import APIStatusError, RateLimitError

from agent_harness.closeout import CloseoutConfig
from agent_harness.config import AgentConfig, LLMProvider
from agent_harness.evals.runner import run_single_trial
from agent_harness.loop.llm import LLMResponse, OpenAICompatibleLLMClient
from scripts.closeout_suite import OUT, TASKS, load_tasks
from scripts.paid_probe import COMMON, MAX_INPUT, MAX_OUTPUT, append, pacing_delay, rows
from scripts.study import code_hash
from scripts.study_report import require, write_json

MODEL = "doubao-seed-2-0-mini-260428"
PROVIDER = LLMProvider.ARK
SECONDARY = LLMProvider.SILICONFLOW
MODELS = {PROVIDER: MODEL, SECONDARY: "Qwen/Qwen3-30B-A3B-Instruct-2507"}
ENDPOINTS = {PROVIDER: "https://ark.cn-beijing.volces.com/api/v3", SECONDARY: "https://api.siliconflow.cn/v1"}
TOKEN_CAP, CNY_CAP = 2_500_000, 1.0
COMMON_SETTINGS = dict(COMMON, max_steps=16, sandbox_mode="docker", tool_timeout_sec=60,
                       max_cost_usd=0.05, explore=False, retrieval="off", skills=False)
ARMS = {
    "baseline": CloseoutConfig(),
    "A": CloseoutConfig(hint=True),
    "B": CloseoutConfig(coverage=True),
    "C": CloseoutConfig(budget="adaptive"),
    "D": CloseoutConfig(hint=True, coverage=True),
    "E": CloseoutConfig(hint=True, coverage=True, budget="adaptive"),
}


def schedule(provider=PROVIDER):
    if provider == SECONDARY:
        for i, task_id in enumerate(TASKS):
            for arm in (("baseline", "E") if i % 2 == 0 else ("E", "baseline")):
                yield task_id, arm
        return
    names = list(ARMS)
    for i, task_id in enumerate(TASKS):
        for arm in names[i * 2:] + names[:i * 2]:
            yield task_id, arm


def manifest(out: Path = OUT, provider=PROVIDER):
    setup = json.loads((out / "suite.json").read_text(encoding="utf8"))
    return dict(
        model=MODELS[provider], provider=provider.value, suite=setup["sha256"], tasks=list(TASKS),
        runtime=code_hash(), driver=sha256(Path(__file__).read_bytes()).hexdigest(),
        settings=COMMON_SETTINGS, max_output=MAX_OUTPUT, thinking=False,
        token_cap=TOKEN_CAP, cny_cap=CNY_CAP, schedule=[list(s) for s in schedule(provider)],
        arms={a: opt.model_dump(mode="json") for a, opt in ARMS.items()
              if provider == PROVIDER or a in ("baseline", "E")},
        pairing="sha256(previous, task, model, settings, messages, tools), pytest duration removed",
    )


def reserve(calls: list, config: AgentConfig, *, token_cap=TOKEN_CAP, cny_cap=CNY_CAP) -> float:
    window = config.estimate_cost_cny(MAX_INPUT, MAX_OUTPUT)
    require(window is not None and config.model == MODELS.get(config.provider),
            "本实验只能使用已指定的付费模型")
    require(0 < token_cap <= TOKEN_CAP and 0 < cny_cap <= CNY_CAP, "无效的批次上限")
    if (sum(c["total_tokens"] for c in calls) + MAX_INPUT + MAX_OUTPUT > token_cap
            or sum(c["cost_cny"] for c in calls) + window > cny_cap):
        raise RuntimeError("剩余额度不足以预留一次完整调用，停止新增请求")
    return window


def without_durations(messages):
    """所有组在入模前去掉 pytest 总结行的耗时。保持真实断言、工具 ID 和完整源码不变。"""
    cleaned = []
    names = {}
    for msg in messages:
        for tc in msg.get("tool_calls") or []:
            names[tc["id"]] = tc["function"]["name"]
        content = msg.get("content")
        if isinstance(content, str) and (
            names.get(msg.get("tool_call_id")) == "run_pytest"
            or (msg["role"] == "user" and content.startswith(("局部自测通过", "【系统客观验收未通过】")))
        ):
            content = re.sub(r"(?m)(\b(?:passed|failed|errors?|skipped|warnings?|deselected)) in \d+\.\d+s(?=\s*$)",
                             r"\1", content)
            msg = dict(msg, content=content)
        cleaned.append(msg)
    return cleaned


def fingerprint(payload) -> str:
    return sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf8")).hexdigest()


class PairedModel(OpenAICompatibleLLMClient):
    """完全相同的请求序列只付费一次。每个工具仍在独立沙盒实际执行。"""
    def __init__(self, config, out, task_id, run_id, prior, *, cache_only=False,
                 token_cap=TOKEN_CAP, cny_cap=CNY_CAP, required_prefix=()):
        self.prior = prior
        self.token_cap, self.cny_cap = token_cap, cny_cap
        self.required_prefix = tuple(required_prefix)
        require(config.model == MODELS[config.provider]
                and config.base_url == ENDPOINTS[config.provider], "拒绝替换实验端点")
        self.cache_only = cache_only
        if cache_only:
            self.config = config
        else:
            super().__init__(config, max_output_tokens=MAX_OUTPUT, request_timeout_sec=120.0)
        self.out, self.task_id, self.run_id = out, task_id, run_id
        self.previous = ""
        self.step = 0

    async def aclose(self):
        if not self.cache_only:
            await super().aclose()

    async def chat(self, messages, tools):
        cleaned = without_durations(messages)
        key = fingerprint([self.previous, self.task_id, self.config.model, self.config.temperature, MAX_OUTPUT,
                           "thinking-disabled" if self.config.provider == PROVIDER else "instruct", cleaned, tools])
        if self.step < len(self.required_prefix):
            require(key == self.required_prefix[self.step], "处理条件生效前输入已分叉，停止对照")
        journal = self.out / "calls.jsonl"
        calls = rows(journal)
        path = self.out / "responses" / (key + ".json")
        entry = dict(run=self.run_id, step=self.step + 1, key=key, previous=self.previous)
        existing = next((c for c in calls if c["key"] == key and not c.get("error")), None)
        if existing:
            raw = json.loads(path.read_text(encoding="utf8"))
            require(existing["digest"] == fingerprint(raw), "复用响应校验失败")
            response = LLMResponse.model_validate(raw)
            require(response.usage.served_model == self.config.model
                    and all(existing[k] == v for k, v in response.usage.model_dump().items()), "缓存用量或模型不符")
            source = existing["run"]
        else:
            require(self.step >= len(self.required_prefix), "缺少已配对的响应，拒绝重复付费")
            require(not self.cache_only, "当前请求与归档不匹配，离线复验拒绝联网")
            require(not path.exists(), "有未入账的响应，拒绝重复发起付费请求")
            window = reserve(self.prior + calls, self.config, token_cap=self.token_cap, cny_cap=self.cny_cap)
            delay = pacing_delay(calls, self.config.provider, time.time())
            if delay:
                await asyncio.sleep(delay)
            pending = self.out / "pending.json"
            paid = dict(**entry, variant=self.config.provider.value + "-" + self.run_id,
                        total_tokens=MAX_INPUT + MAX_OUTPUT, cost_cny=window)
            write_json(pending, paid)
            try:
                response = await super().chat(cleaned, tools)
                u = response.usage
                require(0 < u.prompt_tokens <= MAX_INPUT and 0 <= u.completion_tokens <= MAX_OUTPUT
                        and u.total_tokens == u.prompt_tokens + u.completion_tokens
                        and u.served_model == self.config.model and u.cost_cny is not None, "模型或用量不符合约定")
            except Exception as exc:
                # 出现未知用量按完整窗口预留，避免断连后把请求当作免费。
                status = exc.status_code if isinstance(exc, APIStatusError) else None
                error = f"HTTP {status}" if status else type(exc).__name__
                if status in {400, 401, 402, 403, 404, 422, 429}:
                    paid.update(total_tokens=0, cost_cny=0)
                if status == 429:
                    paid["not_before"] = time.time() + 65
                append(journal, dict(**paid, error=error))
                pending.unlink()
                if status == 429:
                    raise RateLimitError(error, response=exc.response, body=None) from None
                raise RuntimeError(error) from None
            raw = response.model_dump(mode="json")
            write_json(path, raw)
            append(journal, dict(**entry, **u.model_dump(), digest=fingerprint(raw), finished_at=time.time(),
                                 variant=self.config.provider.value + "-" + self.run_id))
            pending.unlink()
            source = self.run_id
        self.step += 1
        self.previous = key
        append(self.out / "requests.jsonl", dict(**entry, source=source))
        return response


def spend(out: Path):
    calls = rows(out / "calls.jsonl")
    return dict(requests=len(calls), tokens=sum(c["total_tokens"] for c in calls),
                cny=round(sum(c["cost_cny"] for c in calls), 8),
                errors=sum("error" in c for c in calls))


async def run(root: Path = OUT, provider=PROVIDER):
    tasks = load_tasks(root)
    out = root if provider == PROVIDER else root / "qwen"
    with FileLock(str(root / "closeout.lock"), timeout=0):
        out.mkdir(parents=True, exist_ok=True)
        prior = []
        if provider == SECONDARY:
            primary = json.loads((root / "manifest.json").read_text(encoding="utf8"))
            require(not (root / "pending.json").exists() and primary["runtime"] == code_hash()
                    and primary["settings"] == COMMON_SETTINGS and primary["suite"] == manifest(root)["suite"]
                    and [[r["task_id"], r["variant"]] for r in rows(root / "trials.jsonl")] == primary["schedule"],
                    "主实验未完成或两组运行配置不一致")
            prior = rows(root / "calls.jsonl")
        else:
            require(not (root / "qwen" / "calls.jsonl").exists(), "跨模型实验已启动，主实验封存")
        require(not (out / "pending.json").exists(), "存在未确认的付费请求，请先核账")
        snap = out / "manifest.json"
        if not snap.exists():
            write_json(snap, manifest(root, provider))
        require(json.loads(snap.read_text(encoding="utf8")) == manifest(root, provider), "设计或运行代码已变更")
        (out / "responses").mkdir(exist_ok=True)
        profile = AgentConfig.from_env(provider=provider).active_profile
        require(profile.has_api_key and profile.model == MODELS[provider], "模型配置不可用")
        ledger = out / "trials.jsonl"
        done = {(r["task_id"], r["variant"]) for r in rows(ledger)}
        for task_id, arm in schedule(provider):
            if (task_id, arm) in done:
                continue
            config = AgentConfig(provider=provider, profiles={provider: profile}, closeout=ARMS[arm],
                                 trace_dir=out / "traces", **COMMON_SETTINGS)
            attempt = 1
            while True:
                batch = f"{out.name}-a{attempt}"
                run_id = f"{batch}-{arm}-{task_id}-t1"
                if not (config.trace_dir / f"{run_id}.jsonl").exists():
                    break
                attempt += 1
            print("START", arm, task_id, "attempt", attempt, flush=True)
            trial = await run_single_trial(
                eval_id=batch, variant=arm, trial_index=1, config=config, task=tasks[task_id],
                llm_factory=lambda cfg: PairedModel(cfg, out, task_id, run_id, prior))
            require(trial.run_id == run_id, "轨迹编号不一致")
            if trial.error or trial.patch_error or trial.stop_reason == "error":
                append(out / "errors.jsonl", trial.model_dump(mode="json"))
                print("STOP", task_id, arm, trial.verifier_reason, spend(out), flush=True)
                raise RuntimeError("已保留单独错误记录，拒绝将系统异常计为策略失败")
            append(ledger, trial.model_dump(mode="json"))
            print("DONE", task_id, arm, trial.stop_reason, trial.verifier_reason,
                  trial.steps_used, trial.total_tokens, spend(out), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="使用本地配置，按实验清单实际请求")
    parser.add_argument("--qwen", action="store_true", help="仅复验基线和全策略组，与主实验合并计费")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    provider = SECONDARY if args.qwen else PROVIDER
    if args.run:
        asyncio.run(run(args.out, provider))
    else:
        load_tasks(args.out)
        out = args.out / "qwen" if args.qwen else args.out
        recorded = out / "manifest.json"
        design = json.loads(recorded.read_text(encoding="utf8")) if recorded.exists() else manifest(args.out, provider)
        print(json.dumps(design, ensure_ascii=False, indent=2))
        print("Recorded", len(rows(out / "trials.jsonl")), spend(out))


if __name__ == "__main__":
    main()
