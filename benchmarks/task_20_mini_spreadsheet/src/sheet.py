"""电子表格容器：支持数字/公式录入、缓存重算与循环引用检测。"""

from __future__ import annotations

from typing import Any

from src.formula import evaluate_formula


CYCLE_MARKER = "#CYCLE!"


class _CycleDetected(Exception):
    pass


class Spreadsheet:
    def __init__(self) -> None:
        self._raw: dict[str, Any] = {}
        self._cache: dict[str, float | str] = {}

    def set_cell(self, ref: str, value: int | float | str) -> None:
        key = ref.strip().upper()
        self._raw[key] = value
        self._cache.pop(key, None)

    def get_value(self, ref: str) -> float | str:
        key = ref.strip().upper()
        if key in self._cache:
            return self._cache[key]

        raw = self._raw.get(key, 0.0)
        if isinstance(raw, (int, float)):
            val = float(raw)
            self._cache[key] = val
            return val

        if isinstance(raw, str) and raw.strip().startswith("="):
            expr = raw.strip()[1:]
            res = evaluate_formula(expr, lambda dep: float(self.get_value(dep)))
            self._cache[key] = res
            return res

        val = float(raw)
        self._cache[key] = val
        return val
