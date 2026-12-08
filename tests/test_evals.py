"""5 个自建任务仓库完整性自检 + 自动化评测与 A/B 报告单测。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from agent_harness.config import AgentConfig
from agent_harness.evals import (
    load_benchmark_tasks,
    render_markdown_report,
    run_eval_suite,
)
from agent_harness.loop import LLMResponse
from agent_harness.sandbox import SandboxWorkspace, run_subprocess_in_sandbox
from agent_harness.schemas import TokenUsage, ToolCall


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS_DIR = PROJECT_ROOT / "benchmarks"


def test_all_five_benchmarks_load_and_fail_pytest_cleanly_before_fix() -> None:
    """基准自检：全部 12 个梯度任务仓库（含 v1 原始 5 条 + v2 扩容 7 条）元数据合法，且未修复态跑 pytest 必为断言失败（exit_code=1）。"""
    tasks = load_benchmark_tasks(BENCHMARKS_DIR)
    assert len(tasks) >= 12
    ids = [t.task_id for t in tasks]
    for v1_id in (
        "task_01_rate_limiter",
        "task_02_ini_parser",
        "task_03_lru_cache",
        "task_04_cart_discount",
        "task_05_task_dag",
    ):
        assert v1_id in ids
    diffs = {t.difficulty for t in tasks}
    assert diffs == {"easy", "medium", "hard"}

    async def _check_all() -> None:
        for task in tasks:
            with SandboxWorkspace(task.repo_path) as sb:
                res = await run_subprocess_in_sandbox(
                    [sys.executable, "-m", "pytest", "-q"],
                    cwd=sb.root,
                    timeout_sec=15.0,
                )
                assert res.timed_out is False, f"{task.task_id} timed out!"
                assert res.exit_code == 1, (
                    f"{task.task_id} expected pytest assertion failure (exit_code=1), "
                    f"got exit_code={res.exit_code}\n{res.stdout}\n{res.stderr}"
                )

    asyncio.run(_check_all())


def test_eval_suite_ab_masking_and_trial_isolation(tmp_path: Path) -> None:
    """离线验证自动化评测引擎：A/B 开/关折叠对比、实时 trials.jsonl 落盘、单试次异常隔离与报告渲染。"""
    # 造 2 个微型任务用于快速离线测试
    bench = tmp_path / "mini_bench"
    for idx in (1, 2):
        tdir = bench / f"task_0{idx}_demo"
        (tdir / "src").mkdir(parents=True)
        (tdir / "tests").mkdir(parents=True)
        (tdir / "task.json").write_text(
            json.dumps(
                {
                    "task_id": f"task_0{idx}_demo",
                    "title": f"Demo {idx}",
                    "bug_type": "logic",
                    "prompt": f"修复 task {idx}",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (tdir / "src" / "mod.py").write_text("def val():\n    return 0\n", encoding="utf-8", newline="\n")
        (tdir / "tests" / "test_mod.py").write_text(
            "from src.mod import val\ndef test_val():\n    assert val() == 1\n",
            encoding="utf-8",
            newline="\n",
        )

    tasks = load_benchmark_tasks(bench)
    assert len(tasks) == 2

    class _DynamicFakeLLM:
        """task_01 修复成功并按收到的消息字符数模拟 prompt_tokens；task_02 故意抛异常测隔离。"""

        def __init__(self, cfg: AgentConfig) -> None:
            self.cfg = cfg
            self.step = 0

        async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
            self.step += 1
            prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
            usage = TokenUsage(
                prompt_tokens=prompt_chars,
                completion_tokens=30,
                total_tokens=prompt_chars + 30,
                cost_usd=0.001,
            )
            if "修复 task 2" in str(messages[1].get("content", "")):
                raise ValueError("simulated non-recoverable error on task 2")

            if self.step == 1:
                return LLMResponse(
                    tool_calls=[ToolCall(id="r1", name="read_file", arguments_raw='{"path":"src/mod.py"}')],
                    usage=usage,
                )
            if self.step == 2:
                return LLMResponse(
                    tool_calls=[ToolCall(id="r2", name="read_file", arguments_raw='{"path":"tests/test_mod.py"}')],
                    usage=usage,
                )
            if self.step == 3:
                return LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="e1",
                            name="edit_file",
                            arguments_raw=json.dumps(
                                {"path": "src/mod.py", "old_text": "return 0", "new_text": "return 1"}
                            ),
                        )
                    ],
                    usage=usage,
                )
            return LLMResponse(content="修复完成！", usage=usage)

    cfg = AgentConfig(max_steps=6, keep_recent_tool_messages=1)
    report = asyncio.run(
        run_eval_suite(
            config=cfg,
            tasks=tasks,
            repeats=2,
            ab_masking=True,
            output_dir=tmp_path / "runs",
            eval_id="eval-smoke-ab",
            llm_factory=lambda c: _DynamicFakeLLM(c),
        )
    )

    assert len(report.variants) == 2
    assert len(report.trials) == 8  # 2 variants × 2 tasks × 2 repeats

    # 每组 4 趟：task_01 过 2 趟，task_02 异常隔离挂 2 趟 -> Pass@1 = 50%
    for v in report.variants:
        assert v.total_trials == 4
        assert v.passed_trials == 2
        assert v.pass_at_1 == 0.5
        assert v.per_task_pass_rate == {"task_01_demo": 1.0, "task_02_demo": 0.0}

    # 校验实时 trials.jsonl、report.json、report.md 全部完整落盘
    run_dir = Path(report.output_dir)
    assert len((run_dir / "trials.jsonl").read_text(encoding="utf-8").splitlines()) == 8
    assert (run_dir / "report.json").exists()
    md = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "A/B 对照结论" in md
    assert "随机波动影响" in md
    assert "分难度梯度拆解" in md
    assert "INFRA_OR_RUNTIME_ERROR" in md
    assert render_markdown_report(report) == md
