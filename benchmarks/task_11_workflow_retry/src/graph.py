"""工作流 DAG 校验与下游节点可达性查询。"""

from __future__ import annotations

from src.models import NodeSpec


def validate_dag(nodes: dict[str, NodeSpec]) -> None:
    """校验依赖存在且无环，非法时抛 ValueError。"""
    for name, spec in nodes.items():
        for dep in spec.deps:
            if dep not in nodes:
                raise ValueError(f"Node {name!r} depends on unknown node {dep!r}")

    # Kahn 拓扑检测环
    indegree = {name: len(spec.deps) for name, spec in nodes.items()}
    children: dict[str, list[str]] = {name: [] for name in nodes}
    for name, spec in nodes.items():
        for dep in spec.deps:
            children[dep].append(name)

    queue = [n for n, deg in indegree.items() if deg == 0]
    visited = 0
    while queue:
        cur = queue.pop()
        visited += 1
        for nxt in children[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if visited != len(nodes):
        raise ValueError("Cycle detected in workflow DAG")


def get_downstream(nodes: dict[str, NodeSpec], start: str) -> set[str]:
    """返回依赖 `start` 的全部下游传递后代节点集合（不含 start 自身）。"""
    direct = {name for name, spec in nodes.items() if start in spec.deps}
    return direct
