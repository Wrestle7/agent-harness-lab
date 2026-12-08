"""嵌套事务 KV 墓碑隔离、None 值区分、Savepoint 回滚与 keys 视图测试。"""

import pytest

from src.errors import SavepointError
from src.store import TransactionalKV


def test_delete_tombstone_blocks_parent_and_allows_none_values() -> None:
    kv = TransactionalKV()
    kv.set("a", 10)
    kv.set("b", 20)

    kv.begin()
    # 允许将值显式设置为 None，不能和“删除”混淆
    kv.set("nullable", None)
    assert kv.exists("nullable") is True
    assert kv.get("nullable", "FALLBACK") is None

    # 删除已提交的键 a，get 必须返回默认值而非穿透读到旧值 10
    assert kv.delete("a") is True
    assert kv.exists("a") is False
    assert kv.get("a", "GONE") == "GONE"
    assert kv.keys() == ["b", "nullable"]

    kv.commit()
    assert kv.exists("a") is False
    assert kv.exists("nullable") is True
    assert kv.get("nullable", "FALLBACK") is None
    assert kv.keys() == ["b", "nullable"]


def test_savepoint_rollback_unwinds_multiple_layers_and_stays_reusable() -> None:
    kv = TransactionalKV()
    kv.set("x", 1)

    kv.begin()
    kv.set("x", 2)
    kv.savepoint("sp1")
    kv.set("x", 3)
    kv.set("y", 100)
    kv.savepoint("sp2")
    kv.set("x", 4)
    kv.delete("y")
    kv.set("z", 200)

    # 回滚到 sp1：sp2 与 sp1 之后的全部修改（x=3/4, y, z）必须全部撤销，恢复 x=2
    kv.rollback_to("sp1")
    assert kv.get("x") == 2
    assert kv.exists("y") is False
    assert kv.exists("z") is False
    assert kv.keys() == ["x"]

    # sp2 已被撤销，再次回滚到 sp2 必须报 SavepointError
    with pytest.raises(SavepointError):
        kv.rollback_to("sp2")

    # sp1 自身仍有效：继续修改后再次 rollback_to("sp1") 仍能回到 x=2
    kv.set("x", 99)
    kv.rollback_to("sp1")
    assert kv.get("x") == 2

    kv.commit()
    assert kv.get("x") == 2
    assert kv.keys() == ["x"]
