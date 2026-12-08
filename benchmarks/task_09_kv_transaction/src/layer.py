"""单层事务增量写缓存（支持写覆盖与删除标记）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class TxLayer:
    savepoint_name: str | None = None
    writes: dict[str, Any] = field(default_factory=dict)

    def put(self, key: str, value: Any) -> None:
        self.writes[key] = value

    def mark_deleted(self, key: str) -> None:
        self.writes[key] = None

    def has_entry(self, key: str) -> bool:
        return key in self.writes

    def is_deleted(self, key: str) -> bool:
        return key in self.writes and self.writes[key] is None

    def raw_value(self, key: str) -> Any:
        return self.writes[key]
