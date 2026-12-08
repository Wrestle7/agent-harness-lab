"""Hidden holdout tests for task_11_workflow_retry."""

import asyncio
from src.executor import WorkflowExecutor
from src.models import NodeSpec, NodeStatus, RetryConfig


def test_hidden_deep_chain_skip_and_diamond_allow_failure() -> None:
    calls = {"retry_node": 0}

    async def _retry_once_and_pass(ctx: dict) -> int:
        calls["retry_node"] += 1
        if calls["retry_node"] == 1:
            raise TimeoutError("retry me")
        return 42

    async def _always_fail(ctx: dict) -> None:
        raise RuntimeError("hard")

    async def _soft_fail(ctx: dict) -> None:
        raise RuntimeError("soft")

    async def _join(ctx: dict) -> dict:
        return {"retry_val": ctx["r"], "soft_val": ctx["soft"]}

    specs = [
        NodeSpec(name="f1", fn=_always_fail),
        NodeSpec(name="f2", fn=_join, deps=("f1",)),
        NodeSpec(name="f3", fn=_join, deps=("f2",)),
        NodeSpec(name="f4", fn=_join, deps=("f3",)),
        NodeSpec(
            name="r",
            fn=_retry_once_and_pass,
            retry=RetryConfig(max_retries=1, retryable_exceptions=(TimeoutError,)),
        ),
        NodeSpec(name="soft", fn=_soft_fail, allow_failure=True),
        NodeSpec(name="join", fn=_join, deps=("r", "soft")),
    ]
    rep = asyncio.run(WorkflowExecutor(specs).run())
    assert rep.results["f1"].status == NodeStatus.FAILED
    assert rep.results["f2"].status == NodeStatus.SKIPPED
    assert rep.results["f3"].status == NodeStatus.SKIPPED
    assert rep.results["f4"].status == NodeStatus.SKIPPED
    assert rep.results["r"].attempts == 2
    assert rep.results["join"].status == NodeStatus.SUCCESS
    assert rep.results["join"].output == {"retry_val": 42, "soft_val": None}
