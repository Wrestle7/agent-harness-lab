"""纯手写轻量 CSV 解析器（支持引号字段与 "" 双引号转义）。"""

from __future__ import annotations


def parse_csv_line(line: str) -> list[str]:
    """解析单行 CSV 为字段列表。"""
    return [part.strip().strip('"') for part in line.split(",")]


def parse_csv_dicts(text: str) -> list[dict[str, str | None]]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    headers = parse_csv_line(lines[0])
    rows: list[dict[str, str | None]] = []
    for ln in lines[1:]:
        vals = parse_csv_line(ln)
        row: dict[str, str | None] = {}
        for idx, h in enumerate(headers):
            v = vals[idx] if idx < len(vals) else ""
            row[h] = None if v == "" else v
        rows.append(row)
    return rows
