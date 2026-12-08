"""Hidden holdout tests for task_07_event_bus."""

from src.bus import EventBus
from src.matcher import topic_matches


def test_hidden_nested_hash_and_cross_unsubscribe_during_dispatch() -> None:
    assert topic_matches("#.error", "error") is True
    assert topic_matches("#.error", "db.pool.error") is True
    assert topic_matches("a.*.c.#", "a.b.c") is True
    assert topic_matches("a.*.c.#", "a.b.x.c") is False

    bus = EventBus()
    trace: list[str] = []
    target_id_holder: list[str] = []

    def _first(t: str, p: object) -> None:
        trace.append("first")
        bus.unsubscribe(target_id_holder[0])

    bus.subscribe("x.#", _first, priority=50, sub_id="first")
    sid = bus.subscribe("x.*", lambda t, p: trace.append("victim"), priority=20, sub_id="victim")
    target_id_holder.append(sid)
    bus.subscribe("x.*", lambda t, p: trace.append("survivor"), priority=10, once=True, sub_id="survivor")

    rep = bus.publish("x.go")
    assert "first" in trace and "survivor" in trace
    assert rep.errors == {}
    trace.clear()
    bus.publish("x.go")
    assert trace == ["first"]
