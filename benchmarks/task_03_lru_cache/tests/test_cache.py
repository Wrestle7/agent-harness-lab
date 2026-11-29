"""Tests for LRUCache."""

from __future__ import annotations

from src.cache import LRUCache


def test_get_refreshes_recency_before_eviction() -> None:
    cache: LRUCache[str, int] = LRUCache(capacity=2)
    cache.put("a", 1)
    cache.put("b", 2)
    # Access 'a' so 'b' becomes least-recently used
    assert cache.get("a") == 1
    cache.put("c", 3)
    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3
    assert cache.stats.evictions == 1


def test_updating_existing_key_at_full_capacity_does_not_evict() -> None:
    cache: LRUCache[str, int] = LRUCache(capacity=2)
    cache.put("a", 1)
    cache.put("b", 2)
    # Updating existing key 'a' must refresh it and NOT evict 'b'
    cache.put("a", 10)
    assert len(cache) == 2
    assert cache.get("a") == 10
    assert cache.get("b") == 2
    assert cache.stats.evictions == 0
    assert cache.keys_lru_to_mru() == ["a", "b"]


def test_zero_capacity_cache_stores_nothing() -> None:
    cache: LRUCache[str, int] = LRUCache(capacity=0)
    cache.put("x", 99)
    assert len(cache) == 0
    assert cache.get("x") is None
    assert cache.stats.misses == 1
