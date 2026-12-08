"""Cron 单字段解析器（支持 *、*/step、a-b、a-b/step 与逗号列表）。"""

from __future__ import annotations


def parse_field(
    expr: str,
    min_val: int,
    max_val: int,
    *,
    allow_sunday_seven: bool = False,
) -> set[int]:
    """将单个 Cron 字段展开为合法整数集合。"""
    values: set[int] = set()
    for raw_part in expr.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"Empty field segment in {expr!r}")

        if part == "*":
            values.update(range(min_val, max_val + 1))
            continue

        if part.startswith("*/"):
            step = int(part[2:])
            if step <= 0:
                raise ValueError(f"Invalid step: {step}")
            values.update(range(0, max_val + 1, step))
            continue

        if "-" in part:
            start_s, end_s = part.split("-", 1)
            start, end = int(start_s), int(end_s)
            if start > end:
                raise ValueError(f"Invalid range {start}-{end}")
            values.update(range(start, end + 1))
            continue

        val = int(part)
        values.add(val)

    if allow_sunday_seven and 7 in values:
        values.discard(7)
        values.add(0)

    for v in values:
        if v < min_val or v > max_val:
            raise ValueError(f"Value {v} out of bounds [{min_val}, {max_val}]")
    return values
