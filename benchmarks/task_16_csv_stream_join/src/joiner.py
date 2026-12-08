"""关系表内连接与左外连接（Inner / Left Join）。"""

from __future__ import annotations

from typing import Any


Row = dict[str, Any]


def hash_join(
    left: list[Row],
    right: list[Row],
    *,
    left_on: str,
    right_on: str,
    how: str = "inner",
    right_prefix: str = "r_",
) -> list[Row]:
    if how not in {"inner", "left"}:
        raise ValueError(f"Unsupported join type: {how}")

    right_index: dict[Any, Row] = {}
    right_cols: list[str] = []
    for r in right:
        for k in r:
            if k not in right_cols:
                right_cols.append(k)
        right_index[r.get(right_on)] = r

    output: list[Row] = []
    for lrow in left:
        key = lrow.get(left_on)
        rrow = right_index.get(key)
        if rrow is not None:
            merged = dict(lrow)
            for k, v in rrow.items():
                col = f"{right_prefix}{k}" if k in merged else k
                merged[col] = v
            output.append(merged)
        elif how == "left":
            output.append(dict(lrow))
    return output
