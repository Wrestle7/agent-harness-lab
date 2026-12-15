"""只取上游比较修复，再补哈希修复。验证默认验收、逐项证据和独立终审的分歧。"""
from __future__ import annotations

import argparse
import asyncio
from difflib import SequenceMatcher
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_harness.closeout import CloseoutConfig
from agent_harness.config import AgentConfig
from agent_harness.evals.runner import run_hidden_tests_holdout
from agent_harness.loop import PytestCompletionVerifier, make_no_test_edit_guard
from agent_harness.loop.completion import CompletionController
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.trace import JsonlTraceWriter
from scripts.closeout_suite import OUT, load_tasks
from scripts.real_suite import CACHE, git
from scripts.study_report import require, write_json

TASK = "task_real_01"
FILE = "more_itertools/more.py"
REPO = "more-itertools"


def upstream_edits(seed):
    require((CACHE / "source" / (REPO + ".git")).is_dir(), "需要本地上游镜像")
    before, after = [git(REPO, "show", f"{seed[k]}:{FILE}").decode("utf8").splitlines(keepends=True)
                     for k in ("base", "fix")]
    chunks = [op for op in SequenceMatcher(None, before, after, autojunk=False).get_opcodes() if op[0] != "equal"]
    require(len(chunks) == 2 and all(op[0] == "replace" for op in chunks), "上游修复形态变化")
    result = []
    for step, (_, start, end, new_start, new_end) in enumerate(chunks, 1):
        old_text = "".join(before[start - 2:end + 1])
        new_text = "".join(after[new_start - 2:new_end + 1])
        args = dict(path=FILE, old_text=old_text, new_text=new_text)
        result.append(ToolCall(id=f"upstream-{step}", name="edit_file", arguments_raw=json.dumps(args)))
    return result, "".join(after)


async def edit(box, policy, step, call):
    result = await create_builtin_registry(box).execute(call, permission_policy=policy, step=step)
    require(result.ok, "未能精确应用上游片段")
    return result


async def independent_holdout(task, calls):
    # 只向独立的第二份副本注入隐藏测试，主循环和后续编辑拿不到任何结果。
    with SandboxWorkspace(task.repo_path, mode="docker") as box:
        policy = AutoApprovePolicy(write_guard=make_no_test_edit_guard(box))
        verifier = PytestCompletionVerifier(box, timeout_sec=60)
        for step, call in enumerate(calls, 1):
            await edit(box, policy, step, call)
        require((await verifier.verify()).passed, "独立副本应能通过默认验收")
        passed, reason = await run_hidden_tests_holdout(task.repo_path, box.root, sandbox=box, timeout_sec=60)
        require(reason in {"public_and_hidden_passed", "hidden_tests_failed"}, "独立终审异常")
        return passed


async def reproduce(root):
    task = load_tasks(root)[TASK]
    seed = json.loads((root / "suite.json").read_text(encoding="utf8"))["tasks"][TASK]
    calls, full_text = upstream_edits(seed)
    options = CloseoutConfig(coverage=True, requirements=task.requirements, early_coverage=True)
    cfg = AgentConfig(provider="ark", closeout=options, sandbox_mode="docker", tool_timeout_sec=60)
    observations = []
    with TemporaryDirectory(dir=root) as log, SandboxWorkspace(task.repo_path, mode="docker") as box:
        policy = AutoApprovePolicy(write_guard=make_no_test_edit_guard(box))
        controller = CompletionController(cfg, task.prompt, box, PytestCompletionVerifier(box, timeout_sec=60),
                                          policy, JsonlTraceWriter(Path(log), "upstream"))
        for index, call in enumerate(calls, 1):
            step = 2 * index - 1
            result = await edit(box, policy, step, call)
            controller.observe(step, call, result)
            require(controller.state.verified == 0, "修改后复用了旧证据")
            await controller.after_tools(step)
            first_checks = controller.state.coverage_runs
            ver = await controller.submit(step + 1)
            state = controller.state
            require(state.final_public is True and state.coverage_runs == index, "重复检查或默认验收异常")
            require(first_checks == 1, "首次编辑应提前检查且同一轮任务不重复提前检查")
            require(ver.passed == (index == 2) and state.gaps == (["hash"] if index == 1 else []),
                    "部分修复未触发预期的验收分歧")
            require(not (box.root / "hidden_tests").exists(), "隐藏信息进入在线工作副本")
            observations.append(dict(revision=state.revision, public=state.final_public, accepted=ver.passed,
                                     reason=ver.reason, coverage_runs=state.coverage_runs,
                                     status={k: ev.status for k, ev in state.evidence.items()}))
        require(box.resolve_path(FILE).read_text(encoding="utf8") == full_text, "完整修复未还原上游版本")
    for index, row in enumerate(observations, 1):
        row["hidden"] = await independent_holdout(task, calls[:index])
        require(row["hidden"] == row["accepted"], "逐项检查与独立终审结论不一致")
    return dict(task=TASK, base=seed["base"], fix=seed["fix"], cases=observations)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=OUT)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    result = asyncio.run(reproduce(args.root))
    if args.export:
        if not args.export.exists():
            write_json(args.export, result)
        require(json.loads(args.export.read_text(encoding="utf8")) == result, "复算结果不一致")
    print(result)
