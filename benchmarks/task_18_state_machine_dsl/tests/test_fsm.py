"""层次状态机测试：父态事件冒泡、Guard 择优不误触发钩子、LCA 退入链与异常原子回滚。"""

import pytest

from src.machine import StateMachine
from src.models import StateDef, TransitionDef


def test_guard_selection_does_not_fire_exit_hook_on_rejection() -> None:
    log: list[str] = []
    states = [
        StateDef("draft", on_exit=lambda ctx: log.append("exit:draft")),
        StateDef("vip_review", on_enter=lambda ctx: log.append("enter:vip_review")),
        StateDef("std_review", on_enter=lambda ctx: log.append("enter:std_review")),
    ]
    transitions = [
        TransitionDef("draft", "submit", "vip_review", guard=lambda ctx: ctx.get("amount", 0) >= 1000),
        TransitionDef("draft", "submit", "std_review", guard=lambda ctx: ctx.get("amount", 0) > 0),
    ]

    fsm = StateMachine(states=states, transitions=transitions, initial="draft", context={"amount": 0})
    # 两条 Guard 均拒绝 -> 返回 False 且不得触发 exit:draft！
    assert fsm.send("submit") is False
    assert fsm.current == "draft"
    assert log == []

    # amount=500 -> 第 1 条 Guard 拒绝，继续匹配第 2 条成功进入 std_review
    fsm.context["amount"] = 500
    assert fsm.send("submit") is True
    assert fsm.current == "std_review"
    assert log == ["exit:draft", "enter:std_review"]


def test_parent_bubbling_and_lca_exit_enter_order() -> None:
    log: list[str] = []
    states = [
        StateDef("active", on_enter=lambda c: log.append("enter:active"), on_exit=lambda c: log.append("exit:active")),
        StateDef("running", parent="active", on_enter=lambda c: log.append("enter:running"), on_exit=lambda c: log.append("exit:running")),
        StateDef("paused", parent="active", on_enter=lambda c: log.append("enter:paused"), on_exit=lambda c: log.append("exit:paused")),
        StateDef("stopped", on_enter=lambda c: log.append("enter:stopped")),
    ]
    transitions = [
        TransitionDef("running", "pause", "paused"),
        # cancel 定义在父态 active 上，处于子态 paused 时必须冒泡命中
        TransitionDef("active", "cancel", "stopped"),
    ]
    fsm = StateMachine(states=states, transitions=transitions, initial="running")

    # 同父态 active 下从 running -> paused，公共祖先 active 不应退出也不应重进
    assert fsm.send("pause") is True
    assert fsm.current == "paused"
    assert log == ["exit:running", "enter:paused"]

    # 子态 paused 发送 cancel 冒泡命中父态 active -> 先退 paused，再退 active，最后进 stopped
    log.clear()
    assert fsm.send("cancel") is True
    assert fsm.current == "stopped"
    assert log == ["exit:paused", "exit:active", "enter:stopped"]


def test_action_exception_rolls_back_state_and_context_atomically() -> None:
    def _bad_action(ctx: dict) -> None:
        ctx["step"] = "corrupted"
        raise RuntimeError("action failed")

    states = [StateDef("s1"), StateDef("s2")]
    transitions = [TransitionDef("s1", "go", "s2", action=_bad_action)]
    fsm = StateMachine(states=states, transitions=transitions, initial="s1", context={"step": "clean"})

    with pytest.raises(RuntimeError):
        fsm.send("go")
    assert fsm.current == "s1"
    assert fsm.context["step"] == "clean"
