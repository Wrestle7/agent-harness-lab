"""Hidden holdout tests for task_03_lru_cache."""

from src.cache import LRUCache


def test_hidden_interleaved_updates_and_eviction_order() -> None:
    c: LRUCache[str, str] = LRUCache(capacity=3)
    c.put("k1", "v1")
    c.put("k2", "v2")
    c.put("k3", "v3")
    c.put("k1", "v1_new")  # refresh k1 without evicting
    assert c.get("k2") == "v2"  # refresh k2 -> k3 is now LRU
    c.put("k4", "v4")  # evicts k3
    assert c.get("k3") is None
    assert c.keys_lru_to_mru() == ["k1", "k2", "k4"]
    assert c.stats.evictions == 1
