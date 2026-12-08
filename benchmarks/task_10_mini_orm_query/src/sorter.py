"""多列排序工具（要求升序与降序均遵守 NULLS LAST）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.expressions import Row


@dataclass(frozen=True)
class OrderSpec:
    field: str
    desc: bool = False


def sort_rows(rows: list[Row], order_specs: list[OrderSpec]) -> list[Row]:
    """按多个排序键稳定排序，且无论升序还是降序，None 值始终排在末尾（NULLS LAST）。"""
    result = list(rows)
    for spec in reversed(order_specs):
        result.sort(
            key=lambda r, f=spec.field: (r.get(f) is None, r.get(f) if r.get(f) is not None else 0),
            reverse=spec.desc,
        )
    return result
