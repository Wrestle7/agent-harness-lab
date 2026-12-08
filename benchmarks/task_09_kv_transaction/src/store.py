"""支持嵌套事务与命名 Savepoint 的内存 KV 引擎。"""

from __future__ import annotations

from typing import Any

from src.errors import SavepointError, TransactionError
from src.layer import TxLayer

_MISSING = object()


class TransactionalKV:
    def __init__(self) -> None:
        self._committed: dict[str, Any] = {}
        self._layers: list[TxLayer] = []

    @property
    def in_transaction(self) -> bool:
        return bool(self._layers)

    def begin(self) -> None:
        self._layers.append(TxLayer())

    def savepoint(self, name: str) -> None:
        if not self._layers:
            raise TransactionError("Cannot create savepoint outside a transaction")
        if not name or not name.strip():
            raise SavepointError("Savepoint name cannot be empty")
        self._layers.append(TxLayer(savepoint_name=name))

    def set(self, key: str, value: Any) -> None:
        if self._layers:
            self._layers[-1].put(key, value)
        else:
            self._committed[key] = value

    def delete(self, key: str) -> bool:
        existed = self.exists(key)
        if self._layers:
            self._layers[-1].mark_deleted(key)
        else:
            self._committed.pop(key, None)
        return existed

    def get(self, key: str, default: Any = None) -> Any:
        for layer in reversed(self._layers):
            if layer.has_entry(key):
                if layer.is_deleted(key):
                    continue
                return layer.raw_value(key)
        return self._committed.get(key, default)

    def exists(self, key: str) -> bool:
        for layer in reversed(self._layers):
            if layer.has_entry(key):
                return not layer.is_deleted(key)
        return key in self._committed

    def keys(self) -> list[str]:
        """返回当前可见（含未提交层、排除已删除键）的排序键列表。"""
        return sorted(self._committed.keys())

    def rollback_to(self, name: str) -> None:
        """回滚自指定命名 Savepoint 之后的全部修改，同时保留该 Savepoint 可继续后续操作。"""
        if not self._layers:
            raise TransactionError("No active transaction")
        target_idx = None
        for idx in range(len(self._layers) - 1, -1, -1):
            if self._layers[idx].savepoint_name == name:
                target_idx = idx
                break
        if target_idx is None:
            raise SavepointError(f"Unknown savepoint: {name}")
        self._layers.pop()

    def rollback(self) -> None:
        """回滚最近一次 begin()（连同其上全部 savepoint）。"""
        if not self._layers:
            raise TransactionError("No active transaction to rollback")
        while self._layers:
            layer = self._layers.pop()
            if layer.savepoint_name is None:
                break

    def commit(self) -> None:
        """提交最近一次 begin()（含其上的全部 savepoint）到父层或持久化存储。"""
        if not self._layers:
            raise TransactionError("No active transaction to commit")

        # 找到最近一次 begin() 对应的层索引
        begin_idx = None
        for idx in range(len(self._layers) - 1, -1, -1):
            if self._layers[idx].savepoint_name is None:
                begin_idx = idx
                break
        assert begin_idx is not None

        to_merge = self._layers[begin_idx:]
        del self._layers[begin_idx:]

        if self._layers:
            parent = self._layers[-1]
            for layer in to_merge:
                for k in list(layer.writes.keys()):
                    if layer.is_deleted(k):
                        parent.mark_deleted(k)
                    else:
                        parent.put(k, layer.raw_value(k))
        else:
            for layer in to_merge:
                for k in list(layer.writes.keys()):
                    if layer.is_deleted(k):
                        self._committed.pop(k, None)
                    else:
                        self._committed[k] = layer.raw_value(k)
