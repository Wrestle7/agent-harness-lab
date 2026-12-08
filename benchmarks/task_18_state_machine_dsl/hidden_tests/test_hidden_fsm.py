"""Hidden holdout tests for task_18_state_machine_dsl."""

import pytest
from src.machine import StateMachine
from src.models import StateDef, TransitionDef


def test_hidden_three_level_hierarchy_bubbling_and_child_overrides_parent() -> None:
    log: list[str] = []
    states = [
        StateDef("root", on_enter=lambda c: log.append("+root"), on_exit=lambda c: log.append("-root")),
        StateDef("mid", parent="root", on_enter=lambda c: log.append("+mid"), on_exit=lambda c: log.append("-mid")),
        StateDef("leaf_a", parent="mid", on_enter=lambda c: log.append("+leaf_a"), on_exit=lambda c: log.append("-leaf_a")),
        StateDef("leaf_b", parent="mid", on_enter=lambda c: log.append("+leaf_b"), on_exit=lambda c: log.append("-leaf_b")),
        StateDef("other", on_enter=lambda c: log.append("+other")),
    ]
    transitions = [
        # parent transition should only trigger if child's guarded transition does not match
        TransitionDef("leaf_a", "ev", "leaf_b", guard=lambda c: c.get("use_child", False)),
        TransitionDef("root", "ev", "other"),
    ]
    fsm = StateMachine(states=states, transitions=transitions, initial="leaf_a", context={"use_child": True})
    assert fsm.send("ev") is True
    assert fsm.current == "leaf_b"
    assert log == ["-leaf_a", "+leaf_b"]

    # From leaf_b, no child handler -> bubbles all the way up to root -> exits leaf_b, mid, root then enters other
    log.clear()
    assert fsm.send("ev") is True
    assert fsm.current == "other"
    assert log == ["-leaf_b", "-mid", "-root", "+other"]
