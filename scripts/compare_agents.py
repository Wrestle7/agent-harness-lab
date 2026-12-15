import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager, ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import httpx
from httpx_sse import EventSource

from agent_harness.config import AgentConfig
from agent_harness.evals.runner import load_benchmark_tasks, run_hidden_tests_holdout, run_single_trial
from agent_harness.loop import PytestCompletionVerifier
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.sandbox.patch import export_patch, inspect_patch
from agent_harness.sandbox.process import kill_process_tree
from agent_harness.trace import read_trace

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_TOOLS = {"read_file", "list_files", "grep", "edit_file", "run_pytest"}
SUFFIX = (
    "\n只通过指定仓库工具操作，使用仓库相对路径。最多 25 次模型请求。"
    "请完成实际修改，运行默认 run_pytest，简述改动和验证。"
)


@contextmanager
def meter(cfg, calls, exhausted):
    # 客户端仅持有一次性本地令牌，不向外部 CLI 传递真实 API Key。
    ticket = secrets.token_hex(24)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != f"Bearer {ticket}":
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length", 0))
            if size < 1 or size > 4_000_000:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(size))
            with lock:
                if len(calls) >= 25 or sum(c["cost"] for c in calls) >= 0.35:
                    exhausted.set()
                    self.send_error(400, "comparison budget reached")
                    return
                offered = [tool["function"]["name"] for tool in body.get("tools", [])]
                allowed = {prefix + t for t in PUBLIC_TOOLS for prefix in ("lab_", "mcp__lab__")}
                names = [name for name in offered if name in allowed]
                normalized = {n.removeprefix("lab_").removeprefix("mcp__lab__") for n in names}
                if offered and (len(names) != len(PUBLIC_TOOLS) or normalized != PUBLIC_TOOLS):
                    print("缺少实验工具", offered[:15], flush=True)
                    self.send_error(400, "missing lab tools")
                    return
                if offered:
                    body["tools"] = [t for t in body["tools"] if t["function"]["name"] in names]
                if body.get("model") != cfg.model:
                    self.send_error(400, "unmatched model")
                    return
                body["temperature"] = cfg.temperature
                if body.get("stream"):
                    body["stream_options"] = {"include_usage": True}
                reply = httpx.post(cfg.base_url.rstrip("/") + "/chat/completions", json=body,
                                   headers={"Authorization": "Bearer " + cfg.api_key.get_secret_value()},
                                   timeout=90)
                usage = {}
                if reply.is_success:
                    if "event-stream" in reply.headers.get("content-type", ""):
                        for event in EventSource(reply).iter_sse():
                            if event.data and event.data != "[DONE]":
                                usage = event.json().get("usage") or usage
                    else:
                        usage = reply.json().get("usage") or {}
                else:
                    print("服务返回", reply.status_code, flush=True)
                cost = cfg.estimate_cost_usd(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
                calls.append(dict(status=reply.status_code, tokens=usage.get("total_tokens"), cost=cost,
                                  tools=names))
                self.send_response(reply.status_code)
                self.send_header("Content-Type", reply.headers.get("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(reply.content)))
                self.end_headers()
                self.wfile.write(reply.content)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", ticket
        finally:
            server.shutdown()
            thread.join()


def run_cli(client, cfg, root, scratch, task, out, calls):
    home = scratch / "home"
    home.mkdir()
    work = scratch / "client"
    work.mkdir()
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "SYSTEMDRIVE",
                            "TEMP", "TMP", "DOCKER_HOST", "DOCKER_CONTEXT", "LANG", "LC_ALL"}}
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "app"),
               LOCALAPPDATA=str(home / "local"), XDG_CONFIG_HOME=str(home / "config"),
               XDG_DATA_HOME=str(home / "data"), XDG_STATE_HOME=str(home / "state"),
               XDG_CACHE_HOME=str(home / "cache"), GIT_CEILING_DIRECTORIES=str(scratch),
               PYTHONUTF8="1", PYTHONIOENCODING="utf8", PYTHONDONTWRITEBYTECODE="1",
               NO_COLOR="1", NO_PROXY="127.0.0.1,localhost", KIMI_CLI_NO_AUTO_UPDATE="1",
               KIMI_SHARE_DIR=str(home / "kimi"), OPENCODE_DISABLE_AUTOUPDATE="true",
               OPENCODE_DISABLE_DEFAULT_PLUGINS="true", OPENCODE_DISABLE_CLAUDE_CODE="true",
               OPENCODE_DISABLE_MODELS_FETCH="true", OPENCODE_DISABLE_PROJECT_CONFIG="true",
               OPENCODE_DISABLE_EXTERNAL_SKILLS="true", OPENCODE_DISABLE_FILEWATCHER="true")
    subprocess.run(["git", "init", "-q", "."], cwd=work, env=env, check=True)
    cmd = [sys.executable, str(ROOT / "scripts" / "compare_mcp.py")]
    mcp_env = dict(LAB_REPO=str(root), LAB_IMAGE=cfg.docker_image, PYTHONPATH=str(ROOT / "src"),
                   PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", TEMP=os.environ["TEMP"], TMP=os.environ["TMP"],
                   PATH=os.environ["PATH"])
    exhausted = threading.Event()
    with ExitStack() as stack:
        url, ticket = stack.enter_context(meter(cfg, calls, exhausted))
        private = [ticket]
        if client == "kimicode":
            from compare_mcp import ready_mcp
            data = home / "kimi-code"
            data.mkdir()
            env["KIMI_CODE_HOME"] = str(data)
            (data / "config.toml").write_text(
                'default_model = "lab"\ntelemetry = false\n[providers.lab]\ntype = "openai"\n'
                f'base_url = "{url}"\napi_key = "{ticket}"\n[models.lab]\nprovider = "lab"\n'
                f'model = "{cfg.model}"\nmax_context_size = 128000\ncapabilities = ["tool_use"]\n'
                '[thinking]\nenabled = false\n[loop_control]\nmax_attempts_per_step = 1\n', encoding="utf8")
            service = stack.enter_context(ready_mcp(root, cfg.docker_image))
            private.append(service["headers"]["Authorization"].split()[-1])
            mcp = {"mcpServers": {"lab": service}}
            (data / "mcp.json").write_text(json.dumps(mcp), encoding="utf8")
            agent = data / "lab.md"
            agent.write_text("---\nname: lab\ndescription: Software engineering agent\n"
                             "tools: [mcp__lab__*]\nsubagents: []\n---\n"
                             "You are a coding agent. Work in the supplied repository via lab tools.\n",
                             encoding="utf8")
            default = ROOT / ".tmp_sandbox/tools/kimi-code/node_modules/@moonshot-ai/kimi-code/dist/main.mjs"
            argv = [shutil.which("node") or "node", os.getenv("LAB_KIMI_CODE_JS", str(default)),
                    "--agent-file", str(agent), "--model", "lab", "--prompt", task]
        else:
            name = "labds/" + cfg.model
            config = {"model": name, "small_model": name, "share": "disabled", "autoupdate": False,
                      "enabled_providers": ["labds"], "snapshot": False, "formatter": False, "lsp": False,
                      "provider": {"labds": {"npm": "@ai-sdk/openai-compatible", "name": "labds",
                                              "options": {"baseURL": url, "apiKey": ticket},
                                              "models": {cfg.model: {"name": cfg.model, "tool_call": True,
                                                                    "limit": {"context": 128000, "output": 8192}}}}},
                      "permission": {"*": "deny", "lab_*": "allow"},
                      "mcp": {"lab": {"type": "local", "command": cmd, "environment": mcp_env,
                                      "timeout": 60000, "enabled": True}}}
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
            argv = [shutil.which("opencode") or "opencode", "run", "--pure", "--model", name,
                    "--format", "json", task]
        proc = subprocess.Popen(argv, env=env, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=os.name != "nt")
        try:
            stdout, stderr = proc.communicate(timeout=420)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc.pid)
            proc.communicate()
            raise
        # 本机诊断只保存脱敏后的短尾，第三方服务密钥不会进入 CLI 配置。
        log = (stderr + b"\n" + stdout).decode("utf8", errors="replace")
        for key in private:
            log = log.replace(key, "[local]")
        (out / f"{client}-diagnostic.txt").write_text(log[-5000:], encoding="utf8")
        (out / f"{client}-usage.json").write_text(json.dumps(calls, indent=2), encoding="utf8")
        if (proc.returncode and not exhausted.is_set()) or not calls or any(c["status"] != 200 for c in calls):
            raise RuntimeError(f"{client} 运行异常，退出码 {proc.returncode}，模型请求 {len(calls)}")
        return "budget" if exhausted.is_set() else "cli_exit_0"


async def compare(client, task, cfg, out):
    task = task.model_copy(update={"prompt": task.prompt + SUFFIX})
    started = time.monotonic()
    if client == "harness":
        trial = await run_single_trial(eval_id=out.name, variant="harness", config=cfg,
                                       task=task, trial_index=1)
        if trial.error or trial.patch_error:
            raise RuntimeError(f"harness 运行异常 {trial.verifier_reason}")
        events = read_trace(trial.trace_path)
        tools = [ev.payload for ev in events if ev.event_type == "tool_result"]
        tokens, cost, steps = trial.total_tokens, trial.cost_usd, trial.steps_used
        passed, reason, stop = trial.passed, trial.verifier_reason, trial.stop_reason
        patch = Path(trial.patch_path) if trial.patch_path else None
    else:
        with SandboxWorkspace(task.repo_path, mode="docker") as box, tempfile.TemporaryDirectory() as tmp:
            check = PytestCompletionVerifier(box)
            calls = []
            stop = await asyncio.to_thread(run_cli, client, cfg, box.root, Path(tmp), task.prompt, out, calls)
            tool_log = box.root.parent / "calls.jsonl"
            tools = (list(map(json.loads, tool_log.read_text(encoding="utf8").splitlines()))
                     if tool_log.is_file() else [])
            if not any(c["tools"] for c in calls):
                raise RuntimeError("未发现比较工具")
            if not tools:
                stop = "no_tool_call"
            tokens = sum(c["tokens"] for c in calls) if all(c["tokens"] for c in calls) else None
            cost = round(sum(c["cost"] for c in calls), 6) if tokens else None
            steps = len(calls)
            public = await check.verify()
            passed, reason = False, public.reason
            if public.passed:
                passed, reason = await run_hidden_tests_holdout(task.repo_path, box.root, sandbox=box)
            files = {t["path"] for t in tools if t["name"] == "edit_file" and t["ok"]}
            changes = {p: ((task.repo_path / p).read_bytes(), box.resolve_path(p).read_bytes())
                       for p in sorted(files)}
            patch = export_patch(changes, out / f"{client}.patch") if changes else None
    if patch:
        with SandboxWorkspace(task.repo_path, mode="docker") as replay:
            check = PytestCompletionVerifier(replay)
            inspect_patch(replay.root, patch, write=True)
            red = await check.verify()
            final = red.reason
            if red.passed:
                _, final = await run_hidden_tests_holdout(task.repo_path, replay.root, sandbox=replay)
            if final != reason:
                raise RuntimeError(f"{client} 补丁不可复现")
    elif passed:
        raise RuntimeError("验收通过但无可交付补丁")
    return dict(task=task.task_id, client=client, model=cfg.model, passed=passed, verifier=reason,
                task_sha256=hashlib.sha256(task.prompt.encode()).hexdigest(),
                transport={"kimicode": "http-json", "opencode": "stdio", "harness": "native"}[client],
                protocol=dict(temperature=cfg.temperature, requests=cfg.max_steps,
                              estimate=cfg.max_cost_usd, tools=sorted(PUBLIC_TOOLS), image=cfg.docker_image),
                requests=steps, tokens=tokens, estimate=cost, termination=stop,
                elapsed_with_replay=round(time.monotonic() - started, 2), replay=bool(patch),
                tool_counts=dict(Counter(t["name"] for t in tools)),
                sequence=[t["name"] + ("" if t["ok"] else "!") for t in tools])


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", type=Path)
    parser.add_argument("tasks", nargs="+")
    parser.add_argument("--max-estimate", type=float, default=2.0)
    parser.add_argument("--series", help="同一批次的目录名，便于按实验汇总，不覆盖原记录")
    parser.add_argument("--clients", nargs="+", choices=["harness", "kimicode", "opencode"],
                        default=["harness", "kimicode", "opencode"])
    args = parser.parse_args()
    os.chdir(ROOT)
    temp = ROOT / ".tmp_sandbox/work"
    temp.mkdir(exist_ok=True, parents=True)
    os.environ["TEMP"] = os.environ["TMP"] = tempfile.tempdir = str(temp)
    tasks = {t.task_id: t for t in load_benchmark_tasks(args.suite)}
    if (any(k not in tasks or not k.startswith("task_real_") for k in args.tasks)
            or not args.suite.resolve().is_relative_to(ROOT / "runs/real")):
        parser.error("仅用于本项目生成的开源仓库任务")
    if len(set(args.tasks)) != len(args.tasks) or len(set(args.clients)) != len(args.clients):
        parser.error("任务和客户端不可重复")
    base = ROOT / "runs/compare"
    if args.series is not None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.series):
            parser.error("--series 只能使用小写字母、数字、连字符和下划线")
        base /= args.series
    if not base.resolve().is_relative_to((ROOT / "runs").resolve()):
        parser.error("比较记录须留在 runs 目录内")
    base.mkdir(parents=True, exist_ok=True)
    cfg = AgentConfig.from_env(provider="deepseek", sandbox_mode="docker").model_copy(update=dict(
        max_steps=25, max_cost_usd=0.35, enable_plan_tool=False, temperature=0.0,
        enable_memory=False, enable_observation_masking=False, skills=False, explore=False, retrieval="off"))
    if not cfg.has_api_key:
        parser.error("未配置 DeepSeek")
    spent = 0.0
    for index, key in enumerate(args.tasks):
        out = Path(tempfile.mkdtemp(prefix=key + "-", dir=base))
        print(out, flush=True)
        settings = cfg.model_copy(update={"trace_dir": out / "traces"})
        offset = index % len(args.clients)
        for client in args.clients[offset:] + args.clients[:offset]:
            if spent >= args.max_estimate:
                raise RuntimeError("本批对照达到费用阈值，已保留现有记录")
            result = await compare(client, tasks[key], settings, out)
            (out / f"{client}.json").write_text(json.dumps(result, indent=2), encoding="utf8")
            if result["estimate"] is None:
                raise RuntimeError("未获取完整用量，停止后续派发")
            spent += result["estimate"]
            print(client, result["passed"], result["verifier"], result["requests"], result["tokens"],
                  result["tool_counts"], flush=True)


if __name__ == "__main__":
    asyncio.run(main())
