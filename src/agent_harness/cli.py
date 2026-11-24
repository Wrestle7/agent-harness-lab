"""命令行入口（CLI）。

当前提供：
- `doctor`: 校验 Python 版本、双 API Profile 配置状态（DeepSeek / Qwen）与护栏阈值。
- `run`: 支持选择 API（--provider 或交互式选择）并在执行前二次确认。
"""

from __future__ import annotations

import argparse
import platform
import sys
from collections.abc import Callable
from pathlib import Path

from agent_harness import __version__
from agent_harness.config import AgentConfig, LLMProvider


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
    return parser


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
        print(
            f"已确认使用 {confirmed.provider.value} ({confirmed.model})；"
            "Agent Loop 与受控工具将在 W1 下一步接入。"
        )
        return 2

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
