"""事件总线通配符匹配、优先级、once/退订安全与异常隔离测试。"""

from src.bus import EventBus
from src.matcher import topic_matches


def test_topic_wildcard_single_and_multi_segment() -> None:
    assert topic_matches("orders.*", "orders.created") is True
    assert topic_matches("orders.*", "orders.eu.created") is False
    assert topic_matches("orders.*.paid", "orders.eu.paid") is True
    assert topic_matches("orders.*.paid", "orders.eu.west.paid") is False

    assert topic_matches("orders.#", "orders") is True
    assert topic_matches("orders.#", "orders.created") is True
    assert topic_matches("orders.#", "orders.eu.west.created") is True
    assert topic_matches("orders.#", "orders_v2.created") is False
    assert topic_matches("#", "a.b.c") is True
    assert topic_matches("a.#.z", "a.z") is True
    assert topic_matches("a.#.z", "a.b.c.z") is True


def test_priority_descending_and_registration_tiebreak() -> None:
    bus = EventBus()
    order: list[str] = []
    bus.subscribe("job.*", lambda t, p: order.append("low"), priority=1, sub_id="low")
    bus.subscribe("job.*", lambda t, p: order.append("high1"), priority=10, sub_id="high1")
    bus.subscribe("job.*", lambda t, p: order.append("high2"), priority=10, sub_id="high2")
    bus.subscribe("job.#", lambda t, p: order.append("mid"), priority=5, sub_id="mid")

    report = bus.publish("job.done", {"ok": True})
    assert order == ["high1", "high2", "mid", "low"]
    assert report.called_ids == ["high1", "high2", "mid", "low"]


def test_once_self_unsubscribe_and_exception_isolation() -> None:
    bus = EventBus()
    seen: list[str] = []

    bus.subscribe("evt.run", lambda t, p: seen.append("once1"), priority=30, once=True, sub_id="once1")

    def _boom(t: str, p: object) -> None:
        seen.append("boom")
        raise RuntimeError("handler failed")

    bus.subscribe("evt.run", _boom, priority=20, sub_id="boom")

    unsub_holder: list[str] = []

    def _self_unsub(t: str, p: object) -> None:
        seen.append("self_unsub")
        bus.unsubscribe(unsub_holder[0])

    sid = bus.subscribe("evt.run", _self_unsub, priority=10, sub_id="self_unsub")
    unsub_holder.append(sid)

    bus.subscribe("evt.run", lambda t, p: seen.append("tail"), priority=5, sub_id="tail")

    rep1 = bus.publish("evt.run", 1)
    assert seen == ["once1", "boom", "self_unsub", "tail"]
    assert "boom" in rep1.errors
    assert isinstance(rep1.errors["boom"], RuntimeError)
    assert rep1.called_ids == ["once1", "boom", "self_unsub", "tail"]

    # 第二次派发时 once1 与 self_unsub 已退订，只剩 boom 和 tail
    seen.clear()
    rep2 = bus.publish("evt.run", 2)
    assert seen == ["boom", "tail"]
    assert rep2.called_ids == ["boom", "tail"]
