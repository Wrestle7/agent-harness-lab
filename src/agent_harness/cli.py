"""命令行入口（CLI）。

当前提供：
- `doctor`: 校验 Python 版本、配置加载、API Key 配置状态与 Trace 目录可用性。
- `run`: 预留的 Coding Agent 执行入口（将在 W1 下一模块接入异步 Agent Loop）。
"""

from __future__ import annotations

import argparse
import platform
import sys
from pathlib import Path

from agent_harness import __version__
from agent_harness.config import AgentConfig


def cmd_doctor(env_file: str | None) -> int:
    """运行本地环境与配置自检。"""
    config = AgentConfig.from_env(env_file=env_file)
    trace_dir = Path(config.trace_dir)

    print(f"agent-harness-lab v{__version__}")
    print(f"Python:        {platform.python_version()} ({sys.executable})")
    print(f"Base URL:      {config.base_url}")
    print(f"Model:         {config.model}")
    print(f"API Key:       {'configured (masked)' if config.has_api_key else 'NOT configured (set DEEPSEEK_API_KEY in .env)'}")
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
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("doctor", help="Check Python environment, config, and guardrails")

    run_parser = subparsers.add_parser("run", help="Run Coding Agent on a target repository")
    run_parser.add_argument("--repo", required=True, help="Path to target repository")
    run_parser.add_argument("--task", required=True, help="Bug-fixing task instruction")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        return cmd_doctor(env_file=args.env_file)

    if args.command == "run":
        print("`run` command is wired in the CLI skeleton; Agent Loop & tools will be connected in the next W1 module.")
        return 2

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
