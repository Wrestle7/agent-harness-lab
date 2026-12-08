"""层次状态祖先链与退出/进入路径计算。"""

from __future__ import annotations

from src.models import StateDef


def ancestor_chain(states: dict[str, StateDef], state_name: str) -> list[str]:
    """返回从根状态到当前状态的列表（例如 ['active', 'running']）。"""
    chain: list[str] = []
    cur: str | None = state_name
    seen: set[str] = set()
    while cur is not None:
        if cur in seen:
            raise ValueError(f"Cycle in state hierarchy at {cur!r}")
        seen.add(cur)
        chain.append(cur)
        cur = states[cur].parent
    chain.reverse()
    return chain


def compute_exit_and_enter_paths(
    states: dict[str, StateDef],
    current: str,
    target: str,
) -> tuple[list[str], list[str]]:
    """计算从 `current` 转移到 `target` 时应依次退出的状态列表和依次进入的状态列表。

    规则：若二者共享公共祖先（LCA），只退出 LCA 以下的当前分支（从子到父），再进入 LCA 以下的目标分支（从父到子）。
    """
    return [current], [target]
