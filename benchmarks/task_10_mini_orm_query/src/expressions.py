"""查询条件表达式求值器（支持 eq / ne / gt / lt / ge / le / in_ / is_null / and_ / or_ / not_）。"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any


Row = dict[str, Any]
Predicate = Callable[[Row], bool]


def eq(field: str, value: Any) -> Predicate:
    return lambda row: row.get(field) == value


def ne(field: str, value: Any) -> Predicate:
    return lambda row: row.get(field) != value


def gt(field: str, value: Any) -> Predicate:
    def _eval(row: Row) -> bool:
        return row.get(field) > value
    return _eval


def lt(field: str, value: Any) -> Predicate:
    def _eval(row: Row) -> bool:
        return row.get(field) < value
    return _eval


def ge(field: str, value: Any) -> Predicate:
    def _eval(row: Row) -> bool:
        return row.get(field) >= value
    return _eval


def le(field: str, value: Any) -> Predicate:
    def _eval(row: Row) -> bool:
        return row.get(field) <= value
    return _eval


def in_(field: str, values: Iterable[Any]) -> Predicate:
    allowed = set(values)
    return lambda row: row.get(field) in allowed


def is_null(field: str) -> Predicate:
    return lambda row: row.get(field) is None


def and_(*predicates: Predicate) -> Predicate:
    return lambda row: all(p(row) for p in predicates)


def or_(*predicates: Predicate) -> Predicate:
    return lambda row: any(p(row) for p in predicates)


def not_(predicate: Predicate) -> Predicate:
    return lambda row: not predicate(row)
