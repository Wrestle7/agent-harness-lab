"""从候选版本池中求解满足多方约束的最高兼容版本。"""

from __future__ import annotations

from src.constraints import matches_constraint
from src.version import SemVer


def resolve_highest(available: list[str], constraints: list[str]) -> str | None:
    """返回满足所有约束字符串列表的最高版本；无匹配时返回 None。"""
    parsed = [SemVer.parse(v) for v in available]
    matched = [
        v for v in parsed if all(matches_constraint(v, c) for c in constraints)
    ]
    if not matched:
        return None
    return str(max(matched))
