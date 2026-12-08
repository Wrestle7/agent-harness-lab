"""异步 DAG 工作流调度执行器。"""

from __future__ import annotations

import asyncio
from typing import Any

from src.graph import get_downstream, validate_dag
from src.models import NodeResult, NodeSpec, NodeStatus, WorkflowReport
from src.retry import run_with_retry


class WorkflowExecutor:
    def __init__(self, specs: list[NodeSpec], *, max_concurrency: int = 4) -> None:
        self._nodes: dict[str, NodeSpec] = {}
        for spec in specs:
            if spec.name in self._nodes:
                raise ValueError(f"Duplicate node: {spec.name}")
            self._nodes[spec.name] = spec
        validate_dag(self._nodes)
        self._max_concurrency = max(1, max_concurrency)

    async def run(self) -> WorkflowReport:
        results: dict[str, NodeResult] = {
            name: NodeResult(name=name, status=NodeStatus.PENDING)
            for name in self._nodes
        }
        execution_order: list[str] = []
        outputs: dict[str, Any] = {}
        sem = asyncio.Semaphore(self._max_concurrency)

        async def _exec_node(spec: NodeSpec) -> None:
            async with sem:
                results[spec.name].status = NodeStatus.RUNNING
                dep_context = {d: outputs.get(d) for d in spec.deps}
                ok, attempts, out, err = await run_with_retry(
                    lambda: spec.fn(dep_context),
                    spec.retry,
                )
                execution_order.append(spec.name)
                if ok:
                    outputs[spec.name] = out
                    results[spec.name] = NodeResult(
                        name=spec.name,
                        status=NodeStatus.SUCCESS,
                        attempts=attempts,
                        output=out,
                    )
                else:
                    results[spec.name] = NodeResult(
                        name=spec.name,
                        status=NodeStatus.FAILED,
                        attempts=attempts,
                        error=err,
                    )
                    for child in get_downstream(self._nodes, spec.name):
                        if results[child].status == NodeStatus.PENDING:
                            results[child].status = NodeStatus.SKIPPED

        while True:
            pending = [
                name for name, res in results.items() if res.status == NodeStatus.PENDING
            ]
            if not pending:
                break

            ready: list[NodeSpec] = []
            for name in sorted(pending):
                spec = self._nodes[name]
                if all(results[d].status == NodeStatus.SUCCESS for d in spec.deps):
                    ready.append(spec)

            if not ready:
                raise RuntimeError(f"Workflow stalled with pending nodes: {pending}")

            await asyncio.gather(*(_exec_node(spec) for spec in ready))

        return WorkflowReport(results=results, execution_order=execution_order)
