"""分组聚合函数（COUNT / SUM / AVG / MIN / MAX）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.expressions import Row


@dataclass(frozen=True)
class AggSpec:
    alias: str
    func: str  # "count", "sum", "avg", "min", "max"
    field: str | None = None  # None 或 "*" 表示整行计数


def compute_aggregate(rows: list[Row], spec: AggSpec) -> Any:
    fn = spec.func.lower()
    if fn == "count":
        if spec.field in (None, "*"):
            return len(rows)
        return len([r for r in rows if spec.field in r])

    if spec.field is None:
        raise ValueError(f"Aggregate {spec.func} requires a field name")

    values = [r.get(spec.field) for r in rows if r.get(spec.field) is not None]
    if not values:
        return None

    if fn == "sum":
        return sum(values)
    if fn == "avg":
        return sum(values) / len(rows)
    if fn == "min":
        return min(values)
    if fn == "max":
        return max(values)
    raise ValueError(f"Unsupported aggregate function: {spec.func}")


def group_and_aggregate(
    rows: list[Row],
    group_fields: list[str],
    aggs: list[AggSpec],
) -> list[Row]:
    buckets: dict[tuple[Any, ...], list[Row]] = {}
    for row in rows:
        key = tuple(row.get(f) for f in group_fields)
        buckets.setdefault(key, []).append(row)

    result: list[Row] = []
    for key, group_rows in buckets.items():
        out: Row = {f: val for f, val in zip(group_fields, key)}
        for spec in aggs:
            out[spec.alias] = compute_aggregate(group_rows, spec)
        result.append(out)
    return result
