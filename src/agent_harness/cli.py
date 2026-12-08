"""命令行入口（CLI）。

当前提供：
- `doctor`: 校验 Python 版本、双 API Profile 配置状态（DeepSeek / Qwen）与护栏阈值。
- `run`: 支持选择 API（--provider 或交互式选择）并在执行前二次确认。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import sys
from collections.abc import Callable
from pathlib import Path

from agent_harness import __version__
from agent_harness.config import AgentConfig, LLMProvider, SandboxMode
from agent_harness.evals import TrialResult, load_benchmark_tasks, render_markdown_report, run_eval_suite
from agent_harness.loop import (
    AgentLoop,
    OpenAICompatibleLLMClient,
    PytestCompletionVerifier,
    make_no_test_edit_guard,
)
from agent_harness.memory import ConflictPolicy, LightweightMemoryManager, MemoryBundle
from agent_harness.plan import PlanState, create_plan_tool
from agent_harness.sandbox import SandboxInitError, SandboxWorkspace, check_docker_available
from agent_harness.schemas import RunSummary, StopReason, TraceEvent
from agent_harness.tools import (
    AutoApprovePolicy,
    InteractivePermissionPolicy,
    PermissionPolicy,
    StdioMCPClient,
    create_builtin_registry,
)
from agent_harness.trace import TraceEventCallback


def _format_key_status(configured: bool) -> str:
    return "configured (masked)" if configured else "NOT configured"


def select_and_confirm_provider(
    config: AgentConfig,
    requested_provider: str | None = None,
    auto_confirm: bool = False,
    input_fn: Callable[[str], str] = input,
) -> AgentConfig | None:
    """选择要使用的 LLM API 并在启动前进行确认。

    返回切换后的 AgentConfig；若用户取消则返回 None。
    """
    providers = [LLMProvider.DEEPSEEK, LLMProvider.QWEN]

    if requested_provider is not None:
        chosen_cfg = config.with_provider(requested_provider)
    elif auto_confirm:
        chosen_cfg = config
    else:
        print("请选择要运行的 LLM API：")
        for idx, prov in enumerate(providers, start=1):
            prof = config.profiles[prov]
            default_mark = " [默认]" if prov == config.provider else ""
            print(
                f"  [{idx}] {prov.value:<8} | model={prof.model} | "
                f"base_url={prof.base_url} | key={_format_key_status(prof.has_api_key)}{default_mark}"
            )
        raw_choice = input_fn(f"请输入编号 (1-{len(providers)}) 或名称 [回车默认 {config.provider.value}]: ").strip().lower()
        if not raw_choice:
            chosen_cfg = config
        elif raw_choice in {"1", "deepseek", "ds"}:
            chosen_cfg = config.with_provider(LLMProvider.DEEPSEEK)
        elif raw_choice in {"2", "qwen"}:
            chosen_cfg = config.with_provider(LLMProvider.QWEN)
        else:
            print(f"无效选择: {raw_choice!r}，已取消运行。")
            return None

    active = chosen_cfg.active_profile
    print(
        f"\n即将使用 API -> provider={active.provider.value} | "
        f"model={active.model} | base_url={active.base_url} | "
        f"key={_format_key_status(active.has_api_key)}"
    )

    if auto_confirm:
        return chosen_cfg

    confirm = input_fn("确认使用该 API 继续运行？[Y/n]: ").strip().lower()
    if confirm in {"", "y", "yes"}:
        return chosen_cfg

    print("已取消运行。")
    return None


def cmd_doctor(env_file: str | None, provider: str | None) -> int:
    """运行本地环境与双 API 配置自检。"""
    config = AgentConfig.from_env(env_file=env_file, provider=provider)
    trace_dir = Path(config.trace_dir)

    print(f"agent-harness-lab v{__version__}")
    print(f"Python:        {platform.python_version()} ({sys.executable})")
    print(f"Active API:    {config.provider.value} ({config.model})")
    print("Available APIs:")
    for prov in (LLMProvider.DEEPSEEK, LLMProvider.QWEN):
        prof = config.profiles[prov]
        marker = "*" if prov == config.provider else " "
        print(
            f"  {marker} {prov.value:<8} | model={prof.model} | "
            f"base_url={prof.base_url} | key={_format_key_status(prof.has_api_key)}"
        )
    print(
        f"Guardrails:    max_steps={config.max_steps}, "
        f"max_cost=${config.max_cost_usd:.2f}, "
        f"timeout={config.tool_timeout_sec:.0f}s, "
        f"retries={config.max_validation_retries}, "
        f"loop_repeat={config.loop_repeat_threshold}"
    )
    docker_status = check_docker_available(config.docker_image, timeout_sec=2.0)
    print(f"Sandbox:       default={config.sandbox_mode.value} | docker={docker_status.detail}")
    print(f"Trace Dir:     {trace_dir.resolve()}")
    print("Status:        OK")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-harness",
        description="Native Python Coding Agent Harness (agent-harness-lab)",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env file (default: .env)",
    )
    parser.add_argument(
        "--provider",
        choices=[p.value for p in LLMProvider],
        default=None,
        help="Select LLM API provider: deepseek or qwen",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("doctor", help="Check Python environment, APIs, and guardrails")

    run_parser = subparsers.add_parser("run", help="Run Coding Agent on a target repository")
    run_parser.add_argument("--repo", required=True, help="Path to target repository")
    run_parser.add_argument("--task", required=True, help="Bug-fixing task instruction")
    run_parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive API selection/confirmation (for scripts & evals)",
    )
    run_parser.add_argument(
        "--auto-approve-pytest",
        action="store_true",
        help="Allow run_pytest without interactive high-risk confirmation (for evals)",
    )
    run_parser.add_argument(
        "--no-masking",
        action="store_true",
        help="Disable historical observation masking (for A/B ablation experiments)",
    )
    run_parser.add_argument(
        "--use-mcp",
        action="store_true",
        help="Serve read_file and grep via stdio MCP Server instead of in-process built-ins",
    )
    run_parser.add_argument(
        "--no-plan",
        action="store_true",
        help="Disable update_plan tool during this run",
    )
    run_parser.add_argument(
        "--no-memory",
        action="store_true",
        help="Disable project rules and historical failure memory loading",
    )
    run_parser.add_argument(
        "--memory-file",
        default=None,
        help="Optional path to historical failure memory JSONL file",
    )
    run_parser.add_argument(
        "--sandbox",
        choices=[m.value for m in SandboxMode],
        default=None,
        help="Sandbox execution backend: local (default) or docker",
    )

    eval_parser = subparsers.add_parser(
        "eval", help="Run automated benchmark suite (with optional A/B observation masking)"
    )
    eval_parser.add_argument(
        "--benchmarks",
        default="benchmarks",
        help="Path to benchmarks directory (default: benchmarks)",
    )
    eval_parser.add_argument(
        "--repeats",
        type=int,
        default=3,
        help="Number of repeated runs per task (default: 3)",
    )
    eval_parser.add_argument(
        "--ab",
        action="store_true",
        help="Run A/B comparison (masking_off vs masking_on) on the same benchmark suite",
    )
    eval_parser.add_argument(
        "--output-dir",
        default="runs",
        help="Directory to write eval reports and traces (default: runs)",
    )
    eval_parser.add_argument(
        "--use-mcp",
        action="store_true",
        help="Serve read_file and grep via stdio MCP Server during evaluation",
    )
    eval_parser.add_argument(
        "--sandbox",
        choices=[mode.value for mode in SandboxMode],
        help="Run evaluation tests in a local or Docker sandbox",
    )
    eval_parser.add_argument(
        "--difficulty",
        choices=["easy", "medium", "hard"],
        default=None,
        help="Optional difficulty filter (easy / medium / hard)",
    )
    eval_parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Optional max_steps override for longer multi-file benchmark tasks",
    )
    eval_parser.add_argument(
        "--keep-recent-tools",
        type=int,
        default=None,
        help="Override keep_recent_tool_messages for observation masking experiments",
    )
    eval_parser.add_argument(
        "--working-set-files",
        type=int,
        default=None,
        help="Protect latest fresh read_file outputs for up to N unique files (working-set-aware masking)",
    )
    eval_parser.add_argument(
        "--concurrency",
        type=int,
        default=4,
        help="Number of concurrent evaluation workers via asyncio.Semaphore (default: 4)",
    )
    eval_parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive API selection/confirmation",
    )

    serve_parser = subparsers.add_parser(
        "serve", help="Start FastAPI + SSE service for streaming Agent runs"
    )
    serve_parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    serve_parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    serve_parser.add_argument(
        "--allowed-root",
        action="append",
        default=None,
        help="Allowed repository root directory (repeatable; default: benchmarks)",
    )
    serve_parser.add_argument(
        "--db-path",
        default="runs/server_runs.db",
        help="SQLite database path for run history (default: runs/server_runs.db)",
    )
    serve_parser.add_argument(
        "--max-concurrency",
        type=int,
        default=4,
        help="Maximum concurrent Agent runs (default: 4)",
    )
    return parser


def _summarize_tool_args(arguments_raw: str) -> str:
    """提取工具最核心的参数摘要（如 path/pattern/target），用于 CLI 简洁回显。"""
    try:
        parsed = json.loads(arguments_raw)
    except json.JSONDecodeError:
        return arguments_raw[:40]
    if not isinstance(parsed, dict) or not parsed:
        return ""
    for key in ("path", "target", "pattern"):
        if key in parsed and parsed[key] not in (None, ""):
            val = str(parsed[key])
            return val if len(val) <= 48 else (val[:45] + "...")
    first_k, first_v = next(iter(parsed.items()))
    summary = f"{first_k}={first_v}"
    return summary if len(summary) <= 48 else (summary[:45] + "...")


def make_cli_event_printer(
    print_fn: Callable[[str], None] | None = None,
) -> TraceEventCallback:
    """构造面向 CLI `run` 的轻量实时步骤回显回调（评测模式不挂载，保持静默）。"""
    emit = print_fn or (lambda line: print(line, flush=True))
    arg_summaries: dict[str, str] = {}

    def _on_event(event: TraceEvent) -> None:
        step = event.step
        p = event.payload
        etype = event.event_type

        if etype == "tool_call":
            tc_id = str(p.get("id", ""))
            if tc_id:
                arg_summaries[tc_id] = _summarize_tool_args(str(p.get("arguments_raw", "")))
            return

        if etype == "tool_result":
            tc_id = str(p.get("tool_call_id", ""))
            name = str(p.get("name", "tool"))
            arg_hint = arg_summaries.get(tc_id, "")
            ok = bool(p.get("ok", False))
            duration_ms = float(p.get("duration_ms", 0.0))
            status = "ok" if ok else f"FAIL [{p.get('error_type') or 'error'}]"
            emit(f"[Step {step}] tool: {name}({arg_hint}) -> {status} ({duration_ms:.0f}ms)")
            return

        if etype == "context_masked":
            cnt = int(p.get("masked_count", 0))
            saved = int(p.get("chars_saved", 0))
            noun = "message" if cnt == 1 else "messages"
            emit(f"[Step {step}] context: masked {cnt} old tool {noun} (-{saved:,} chars)")
            return

        if etype == "context_truncated":
            name = str(p.get("name", "tool"))
            orig = int(p.get("original_chars", 0))
            final = int(p.get("final_chars", 0))
            emit(f"[Step {step}] context: truncated {name} output ({orig:,} -> {final:,} chars)")
            return

        if etype == "llm_retry":
            attempt = p.get("attempt")
            max_retries = p.get("max_retries")
            delay = p.get("delay_sec")
            err = p.get("error_type", "error")
            emit(f"[Step {step}] llm: retry {attempt}/{max_retries} in {delay}s ({err})")
            return

        if etype == "verifier_check":
            passed = bool(p.get("passed", False))
            reason = str(p.get("reason", ""))
            if passed:
                emit(f"[Step {step}] verifier: pytest -> PASSED (hash verified)")
            else:
                emit(f"[Step {step}] verifier: pytest -> FAILED [{reason}]")
            return

        if etype == "guardrail_triggered":
            reason = str(p.get("reason", "unknown"))
            emit(f"[Step {step}] guardrail: triggered [{reason}]")
            return

        if etype == "memory_loaded":
            rules_src = p.get("rules_source") or "none"
            lessons = p.get("lesson_ids") or []
            conflicts = p.get("conflict_groups") or []
            emit(
                f"[Step {step}] memory: rules={rules_src}, "
                f"lessons={len(lessons)}, conflicts={len(conflicts)}"
            )
            return

        if etype == "memory_warning":
            emit(f"[Step {step}] memory warning: {p.get('warning', '')}")
            return

        if etype in {"plan_updated", "plan_replanned"}:
            ver = p.get("version", 0)
            done = p.get("completed_items", 0)
            total = p.get("total_items", 0)
            tag = "replan" if etype == "plan_replanned" else "plan"
            reason = f" ({p.get('replan_reason')})" if p.get("replan_reason") else ""
            emit(f"[Step {step}] {tag}: v{ver} ({done}/{total} done){reason}")
            return

        if etype == "tools_filtered":
            total_t = p.get("total_tools", 0)
            sel_t = p.get("selected_tools", 0)
            saved = int(p.get("schema_chars_saved", 0))
            emit(f"[Step {step}] tools: filtered {total_t} -> {sel_t} (-{saved:,} schema chars)")
            return

        if etype == "redundant_read_detected":
            emit(
                f"[Step {step}] guard: redundant read on {p.get('path')} "
                f"(x{p.get('chunk_read_count')})"
            )

    return _on_event


async def _execute_agent_run(
    config: AgentConfig,
    repo_path: str | Path,
    task: str,
    *,
    auto_approve_pytest: bool = False,
    use_mcp: bool = False,
    on_event: TraceEventCallback | None = None,
) -> RunSummary:
    """在隔离沙盒中运行完整 Agent Loop，自动装配防作弊护栏、Plan、轻量 Memory 与 pytest 验证器。"""
    source_repo_name = Path(repo_path).resolve().name
    with SandboxWorkspace(
        repo_path,
        mode=config.sandbox_mode.value,
        docker_image=config.docker_image,
    ) as sandbox:
        write_guard = make_no_test_edit_guard(sandbox)
        policy: PermissionPolicy = (
            AutoApprovePolicy(write_guard=write_guard)
            if auto_approve_pytest
            else InteractivePermissionPolicy(write_guard=write_guard)
        )
        verifier = PytestCompletionVerifier(
            sandbox,
            timeout_sec=config.tool_timeout_sec,
        )
        registry = create_builtin_registry(
            sandbox,
            default_timeout_sec=config.tool_timeout_sec,
        )
        plan_state: PlanState | None = None
        if config.enable_plan_tool:
            plan_state = PlanState()
            registry.register(create_plan_tool(plan_state))

        memory_bundle: MemoryBundle | None = None
        if config.enable_memory:
            mem_mgr = LightweightMemoryManager(
                memory_file=config.memory_file,
                max_rules_chars=config.max_project_rules_chars,
                top_k=config.max_memory_lessons,
                max_lessons_chars=config.max_memory_lessons_chars,
                conflict_policy=ConflictPolicy(config.memory_conflict_policy),
            )
            memory_bundle = mem_mgr.load_for_task(
                repo_root=sandbox.root,
                task=task,
                repo_label=source_repo_name,
            )

        async with OpenAICompatibleLLMClient(config) as llm:
            if use_mcp:
                async with StdioMCPClient.for_readonly_sandbox(
                    sandbox.root,
                    call_timeout_sec=config.tool_timeout_sec,
                ) as mcp_client:
                    await mcp_client.register_into(registry, replace=True)
                    loop = AgentLoop(
                        config=config,
                        llm=llm,
                        registry=registry,
                        permission_policy=policy,
                        verifier=verifier,
                        plan_state=plan_state,
                        memory_bundle=memory_bundle,
                        on_event=on_event,
                    )
                    return await loop.run(task=task)

            loop = AgentLoop(
                config=config,
                llm=llm,
                registry=registry,
                permission_policy=policy,
                verifier=verifier,
                plan_state=plan_state,
                memory_bundle=memory_bundle,
                on_event=on_event,
            )
            return await loop.run(task=task)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        return cmd_doctor(env_file=args.env_file, provider=args.provider)

    if args.command == "run":
        config = AgentConfig.from_env(env_file=args.env_file)
        confirmed = select_and_confirm_provider(
            config=config,
            requested_provider=args.provider,
            auto_confirm=args.yes,
        )
        if confirmed is None:
            return 130
        if not confirmed.has_api_key:
            print(f"错误：所选 provider={confirmed.provider.value} 尚未配置有效 API Key，请先在 .env 中填写。")
            return 1

        overrides: dict[str, object] = {}
        if args.no_masking:
            overrides["enable_observation_masking"] = False
        if args.no_plan:
            overrides["enable_plan_tool"] = False
        if args.no_memory:
            overrides["enable_memory"] = False
        if args.memory_file:
            overrides["memory_file"] = Path(args.memory_file)
        if args.sandbox:
            overrides["sandbox_mode"] = SandboxMode(args.sandbox)
        if overrides:
            confirmed = confirmed.model_copy(update=overrides)

        if confirmed.sandbox_mode == SandboxMode.DOCKER:
            docker_status = check_docker_available(confirmed.docker_image)
            if not docker_status.ready:
                print(f"错误：Docker 沙盒不可用：{docker_status.detail}")
                return 1

        try:
            summary = asyncio.run(
                _execute_agent_run(
                    config=confirmed,
                    repo_path=args.repo,
                    task=args.task,
                    auto_approve_pytest=args.auto_approve_pytest,
                    use_mcp=args.use_mcp,
                    on_event=make_cli_event_printer(),
                )
            )
        except SandboxInitError as exc:
            print(f"沙盒初始化失败：{exc}")
            return 1

        print(f"\n=== Agent Run Summary ({summary.run_id}) ===")
        print(f"Stop Reason: {summary.stop_reason.value}")
        print(
            f"Budget:      steps={summary.budget.steps_used}, "
            f"tokens={summary.budget.total_tokens}, "
            f"cost=${summary.budget.total_cost_usd:.6f}"
        )
        print(f"Trace File:  {summary.trace_path}")
        print(f"Answer:\n{summary.final_answer}")
        return 0 if summary.stop_reason == StopReason.COMPLETED else 1

    if args.command == "eval":
        if args.repeats < 1:
            print("错误：--repeats 必须为 >= 1 的正整数。")
            return 1
        config = AgentConfig.from_env(env_file=args.env_file)
        confirmed = select_and_confirm_provider(
            config=config,
            requested_provider=args.provider,
            auto_confirm=args.yes,
        )
        if confirmed is None:
            return 130
        if not confirmed.has_api_key:
            print(f"错误：所选 provider={confirmed.provider.value} 尚未配置有效 API Key，请先在 .env 中填写。")
            return 1

        try:
            tasks = load_benchmark_tasks(args.benchmarks)
        except (FileNotFoundError, ValueError) as exc:
            print(f"加载评测基准失败：{exc}")
            return 1

        if args.difficulty:
            tasks = [t for t in tasks if t.difficulty == args.difficulty]
            if not tasks:
                print(f"错误：基准目录中未找到 difficulty={args.difficulty} 的任务。")
                return 1

        eval_overrides: dict[str, object] = {}
        if args.max_steps is not None:
            eval_overrides["max_steps"] = args.max_steps
        if args.keep_recent_tools is not None:
            eval_overrides["keep_recent_tool_messages"] = args.keep_recent_tools
        if args.working_set_files is not None:
            eval_overrides["protect_unique_read_files"] = args.working_set_files
        if args.sandbox is not None:
            eval_overrides["sandbox_mode"] = SandboxMode(args.sandbox)
        if eval_overrides:
            confirmed = confirmed.model_copy(update=eval_overrides)

        if confirmed.sandbox_mode == SandboxMode.DOCKER:
            docker_status = check_docker_available(confirmed.docker_image)
            if not docker_status.ready:
                print(f"错误：Docker 沙盒不可用：{docker_status.detail}")
                return 1

        def _print_progress(trial: TrialResult) -> None:
            status = "PASS" if trial.passed else "FAIL"
            print(
                f"  [{trial.variant}] {trial.task_id} #{trial.trial_index} -> {status} "
                f"(stop={trial.stop_reason}, steps={trial.steps_used}, "
                f"tokens={trial.total_tokens}, {trial.latency_sec:.1f}s)",
                flush=True,
            )

        print(
            f"\n开始自动化评测：{len(tasks)} 条任务 × {args.repeats} 次"
            f"（{'A/B 开/关折叠对照' if args.ab else '单组评测'}，并发={max(1, args.concurrency)}）..."
        )
        report = asyncio.run(
            run_eval_suite(
                config=confirmed,
                tasks=tasks,
                repeats=args.repeats,
                ab_masking=args.ab,
                output_dir=args.output_dir,
                use_mcp=args.use_mcp,
                concurrency=max(1, args.concurrency),
                on_trial_complete=_print_progress,
            )
        )
        print("\n" + render_markdown_report(report))
        print(f"报告已落盘至: {report.output_dir}")
        return 0

    if args.command == "serve":
        import uvicorn
        from agent_harness.server import create_app

        config = AgentConfig.from_env(env_file=args.env_file, provider=args.provider)
        allowed_roots = args.allowed_root or ["benchmarks"]
        app = create_app(
            base_config=config,
            allowed_repo_roots=allowed_roots,
            db_path=args.db_path,
            max_concurrent_runs=max(1, args.max_concurrency),
        )
        print(
            f"Starting agent-harness-lab FastAPI + SSE server on http://{args.host}:{args.port} "
            f"(allowed_roots={allowed_roots}, max_concurrency={max(1, args.max_concurrency)})"
        )
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
