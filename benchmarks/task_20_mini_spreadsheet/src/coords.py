"""单元格坐标解析与矩形区域展开（如 A1:B10）。"""

from __future__ import annotations

import re

_CELL_RE = re.compile(r"^([A-Z]+)(\d+)$")


def parse_cell_ref(ref: str) -> tuple[int, int]:
    """将 'A1' 解析为 (col_idx, row_idx)，均为 1-based。"""
    m = _CELL_RE.match(ref.strip().upper())
    if not m:
        raise ValueError(f"Invalid cell ref: {ref!r}")
    col_str, row_str = m.groups()
    col = 0
    for ch in col_str:
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return col, int(row_str)


def format_cell_ref(col: int, row: int) -> str:
    letters: list[str] = []
    c = col
    while c > 0:
        c, rem = divmod(c - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters)) + str(row)


def expand_range(range_expr: str) -> list[str]:
    """展开矩形区域如 'A1:B2' 为 ['A1', 'A2', 'B1', 'B2']（支持逆序坐标自动规范化）。"""
    start_s, end_s = range_expr.split(":", 1)
    c1, r1 = parse_cell_ref(start_s)
    c2, r2 = parse_cell_ref(end_s)
    cells: list[str] = []
    for r in range(r1, r2 + 1):
        cells.append(format_cell_ref(c1, r))
    return cells
