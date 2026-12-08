"""CSV 解析 + 表连接端到端管道。"""

from __future__ import annotations

from typing import Any

from src.csv_reader import parse_csv_dicts
from src.joiner import hash_join


def join_csv_texts(
    left_csv: str,
    right_csv: str,
    *,
    left_on: str,
    right_on: str,
    how: str = "inner",
) -> list[dict[str, Any]]:
    left_rows = parse_csv_dicts(left_csv)
    right_rows = parse_csv_dicts(right_csv)
    return hash_join(left_rows, right_rows, left_on=left_on, right_on=right_on, how=how)
