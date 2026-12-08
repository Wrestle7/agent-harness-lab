"""Hidden holdout tests for task_09_kv_transaction."""

from src.store import TransactionalKV


def test_hidden_nested_tx_delete_reinsert_and_none_preservation() -> None:
    kv = TransactionalKV()
    kv.set("k", "root")
    kv.set("keep_none", None)

    kv.begin()
    kv.delete("k")
    kv.savepoint("s1")
    kv.set("k", None)
    assert kv.exists("k") is True
    assert kv.get("k", "MISS") is None
    assert kv.keys() == ["k", "keep_none"]

    kv.rollback_to("s1")
    assert kv.exists("k") is False
    assert kv.get("k", "MISS") == "MISS"
    assert kv.keys() == ["keep_none"]

    kv.commit()
    assert kv.exists("k") is False
    assert kv.exists("keep_none") is True
