"""异步 DAG 工作流引擎测试：重试语义、异常白名单、传递跳过、allow_failure 与快照隔离。"""

import asyncio
import pytest

from src.executor import WorkflowExecutor
from src.models import NodeSpec, NodeStatus, RetryConfig


class TransientError(RuntimeError):
    pass


class FatalConfigError(ValueError):
    pass


def test_retry_semantics_and_non_retryable_exception_stops_immediately() -> None:
    transient_calls = 0

    async def _flaky(ctx: dict) -> str:
        nonlocal transient_calls
        transient_calls += 1
        if transient_calls < 3:
            raise TransientError("temporary glitch")
        return "recovered"

    fatal_calls = 0

    async def _fatal(ctx: dict) -> str:
        nonlocal fatal_calls
        fatal_calls += 1
        raise FatalConfigError("bad config")

    specs = [
        NodeSpec(
            name="flaky",
            fn=_flaky,
            # max_retries=2 允许 1 次初试 + 2 次重试 = 共 3 次尝试，第 3 次成功
            retry=RetryConfig(max_retries=2, retryable_exceptions=(TransientError,)),
        ),
        NodeSpec(
            name="fatal",
            fn=_fatal,
            # FatalConfigError 不在 retryable_exceptions 中，必须只尝试 1 次立刻失败
            retry=RetryConfig(max_retries=3, retryable_exceptions=(TransientError,)),
        ),
    ]
    report = asyncio.run(WorkflowExecutor(specs).run())
    assert report.results["flaky"].status == NodeStatus.SUCCESS
    assert report.results["flaky"].attempts == 3
    assert report.results["flaky"].output == "recovered"

    assert report.results["fatal"].status == NodeStatus.FAILED
    assert report.results["fatal"].attempts == 1
    assert isinstance(report.results["fatal"].error, FatalConfigError)


def test_transitive_skip_allow_failure_and_independent_branches() -> None:
    async def _fail_hard(ctx: dict) -> None:
        raise RuntimeError("boom")

    async def _fail_soft(ctx: dict) -> None:
        raise RuntimeError("soft fail")

    async def _ok(val: str):
        async def _inner(ctx: dict) -> str:
            return val
        return _inner

    specs = [
        # 分支 1：A 失败 -> B 和 C（孙节点）必须全部传递标记为 SKIPPED，不阻塞整个工作流
        NodeSpec(name="A", fn=_fail_hard),
        NodeSpec(name="B", fn=asyncio.run(_ok("b")), deps=("A",)),
        NodeSpec(name="C", fn=asyncio.run(_ok("c")), deps=("B",)),
        # 分支 2：S 标记 allow_failure=True 失败 -> 下游 T 仍应照常执行成功
        NodeSpec(name="S", fn=_fail_soft, allow_failure=True),
        NodeSpec(name="T", fn=asyncio.run(_ok("t_ran")), deps=("S",)),
        # 分支 3：独立分支 X 正常成功
        NodeSpec(name="X", fn=asyncio.run(_ok("x_ok"))),
    ]

    report = asyncio.run(WorkflowExecutor(specs).run())
    assert report.results["A"].status == NodeStatus.FAILED
    assert report.results["B"].status == NodeStatus.SKIPPED
    assert report.results["C"].status == NodeStatus.SKIPPED
    assert report.results["S"].status == NodeStatus.FAILED
    assert report.results["T"].status == NodeStatus.SUCCESS
    assert report.results["T"].output == "t_ran"
    assert report.results["X"].status == NodeStatus.SUCCESS


def test_downstream_context_isolates_mutable_upstream_outputs() -> None:
    async def _root(ctx: dict) -> dict:
        return {"items": [1, 2]}

    async def _mutator(ctx: dict) -> list:
        ctx["root"]["items"].append(999)
        return ctx["root"]["items"]

    async def _reader(ctx: dict) -> list:
        return list(ctx["root"]["items"])

    specs = [
        NodeSpec(name="root", fn=_root),
        NodeSpec(name="child_a", fn=_mutator, deps=("root",)),
        NodeSpec(name="child_b", fn=_reader, deps=("root",)),
    ]
    report = asyncio.run(WorkflowExecutor(specs, max_concurrency=1).run())
    # child_a 对传入上游字典的原地修改不得污染 root 原始输出或兄弟节点 child_b 拿到的视图
    assert report.results["root"].output == {"items": [1, 2]}
    assert report.results["child_a"].output == [1, 2, 999]
    assert report.results["child_b"].output == [1, 2]
