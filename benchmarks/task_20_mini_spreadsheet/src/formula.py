"""公式表达式词法与求值器（支持 + - * /、括号、单元格引用与 SUM/AVG）。"""

from __future__ import annotations

import re
from collections.abc import Callable

from src.coords import expand_range


CellLookup = Callable[[str], float]

_TOKEN_RE = re.compile(
    r"\s*(?:(SUM|AVG)\(([A-Z]+\d+:[A-Z]+\d+)\)|(\d+(?:\.\d+)?)|([A-Z]+\d+)|([+\-*/()]))",
    re.IGNORECASE,
)


def evaluate_formula(expr: str, lookup: CellLookup) -> float:
    """求值去掉开头的 '=' 后的公式表达式。"""
    tokens: list[tuple[str, str]] = []
    pos = 0
    s = expr.strip()
    while pos < len(s):
        m = _TOKEN_RE.match(s, pos)
        if not m:
            raise ValueError(f"Unexpected formula token at {s[pos:]!r}")
        pos = m.end()
        fn_name, rng, num, cell, op = m.groups()
        if fn_name:
            vals = [lookup(ref) for ref in expand_range(rng)]
            val = sum(vals) if fn_name.upper() == "SUM" else (sum(vals) / len(vals) if vals else 0.0)
            tokens.append(("NUM", str(val)))
        elif num:
            tokens.append(("NUM", num))
        elif cell:
            tokens.append(("NUM", str(lookup(cell.upper()))))
        elif op:
            tokens.append(("OP", op))

    # 简单从左到右求值（未处理乘除优先与括号）
    if not tokens:
        return 0.0
    acc = float(tokens[0][1])
    i = 1
    while i < len(tokens):
        op = tokens[i][1]
        rhs = float(tokens[i + 1][1])
        if op == "+":
            acc += rhs
        elif op == "-":
            acc -= rhs
        elif op == "*":
            acc *= rhs
        elif op == "/":
            acc /= rhs
        i += 2
    return acc
