"""流式内存查询构建器（Query Builder）。"""

from __future__ import annotations

from src.aggregator import AggSpec, group_and_aggregate
from src.expressions import Predicate, Row
from src.sorter import OrderSpec, sort_rows


class Query:
    """不可变链式查询构建器：每次 filter/group_by/having/order_by/limit/offset 返回新 Query。"""

    def __init__(self, rows: list[Row]) -> None:
        self._rows: list[Row] = [dict(r) for r in rows]
        self._where: list[Predicate] = []
        self._group_by: list[str] = []
        self._aggs: list[AggSpec] = []
        self._having: list[Predicate] = []
        self._orders: list[OrderSpec] = []
        self._limit: int | None = None
        self._offset: int = 0

    def filter(self, predicate: Predicate) -> Query:
        self._where.append(predicate)
        return self

    def group_by(self, *fields: str, aggs: list[AggSpec] | None = None) -> Query:
        self._group_by = list(fields)
        self._aggs = list(aggs or [])
        return self

    def having(self, predicate: Predicate) -> Query:
        self._having.append(predicate)
        return self

    def order_by(self, field: str, *, desc: bool = False) -> Query:
        self._orders.append(OrderSpec(field=field, desc=desc))
        return self

    def limit(self, n: int) -> Query:
        if n < 0:
            raise ValueError("limit cannot be negative")
        self._limit = n
        return self

    def offset(self, n: int) -> Query:
        if n < 0:
            raise ValueError("offset cannot be negative")
        self._offset = n
        return self

    def execute(self) -> list[Row]:
        data = [dict(r) for r in self._rows]

        for pred in self._where:
            data = [r for r in data if pred(r)]

        for pred in self._having:
            data = [r for r in data if pred(r)]

        if self._group_by or self._aggs:
            data = group_and_aggregate(data, self._group_by, self._aggs)

        if self._orders:
            data = sort_rows(data, self._orders)

        if self._limit is not None:
            data = data[: self._limit]
        if self._offset:
            data = data[self._offset :]

        return data
