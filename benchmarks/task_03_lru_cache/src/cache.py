"""Fixed-capacity Least Recently Used (LRU) cache."""

from __future__ import annotations

from collections import OrderedDict
from typing import Generic, TypeVar

from src.stats import CacheStats

K = TypeVar("K")
V = TypeVar("V")


class LRUCache(Generic[K, V]):
    """In-memory LRU cache supporting capacity >= 0."""

    def __init__(self, capacity: int) -> None:
        if capacity < 0:
            raise ValueError("capacity must be non-negative")
        self.capacity = capacity
        self._store: OrderedDict[K, V] = OrderedDict()
        self.stats = CacheStats()

    def __len__(self) -> int:
        return len(self._store)

    def get(self, key: K, default: V | None = None) -> V | None:
        """Fetch key and mark it as most-recently used."""
        if key not in self._store:
            self.stats.misses += 1
            return default
        self.stats.hits += 1
        return self._store[key]

    def put(self, key: K, value: V) -> None:
        """Insert or update key, evicting least-recently used item only when adding a new key past capacity."""
        if self.capacity == 0:
            return
        if len(self._store) >= self.capacity:
            self._store.popitem(last=False)
            self.stats.evictions += 1
        self._store[key] = value
        self._store.move_to_end(key)

    def keys_lru_to_mru(self) -> list[K]:
        """Return keys ordered from least recently used to most recently used."""
        return list(self._store.keys())
