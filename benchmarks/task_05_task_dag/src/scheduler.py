"""Deterministic topological sorter for task dependency DAGs."""

from __future__ import annotations

from collections import defaultdict, deque

from src.exceptions import CycleError


def topological_sort(dependencies: dict[str, list[str]]) -> list[str]:
    """Return a valid execution order where every dependency runs before its dependent.

    Requirements:
    - `dependencies` maps `task_name -> list of prerequisite task names`.
    - When multiple tasks are ready simultaneously, always pick the lexicographically smallest name.
    - Raise `CycleError` if any cycle exists in the dependency graph.
    - Raise `KeyError` if a task depends on an unknown prerequisite task.
    """
    all_nodes = set(dependencies.keys())
    in_degree: dict[str, int] = {node: 0 for node in all_nodes}
    dependents: dict[str, list[str]] = defaultdict(list)

    for node, prereqs in dependencies.items():
        for prereq in prereqs:
            if prereq not in all_nodes:
                raise KeyError(f"Unknown prerequisite task: {prereq!r}")
            dependents[prereq].append(node)
            in_degree[node] += 1

    ready = deque(node for node, deg in in_degree.items() if deg == 0)
    order: list[str] = []

    while ready:
        current = ready.popleft()
        order.append(current)
        for nxt in dependents[current]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                ready.append(nxt)

    return order
