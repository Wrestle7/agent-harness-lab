"""多阶段模板引擎全链路测试：同行多标签、注释剥离、嵌套 elif/for、过滤器与作用域隔离。"""

from dataclasses import dataclass

from src.evaluator import render


@dataclass
class Profile:
    display_name: str


def test_multiple_tags_on_same_line_and_comment_stripping() -> None:
    tpl = "Hello {{ first }} and {{ second }}!{# internal comment {{ ignored }} #} Done."
    out = render(tpl, {"first": "Alice", "second": "Bob"})
    assert out == "Hello Alice and Bob! Done."


def test_nested_if_elif_else_blocks() -> None:
    tpl = (
        "{% if score == 100 %}perfect"
        "{% elif high %}great"
        "{% else %}keep trying"
        "{% endif %}"
    )
    assert render(tpl, {"score": 100, "high": False}) == "perfect"
    assert render(tpl, {"score": 85, "high": True}) == "great"
    assert render(tpl, {"score": 50, "high": False}) == "keep trying"


def test_filters_default_preserves_zero_and_safe_skips_autoescape() -> None:
    # default 仅在 None 或空字符串 "" 时生效，0 与 False 是合法有效值不能被替换
    assert render("cnt={{ count | default:99 }}", {"count": 0}) == "cnt=0"
    assert render("flag={{ ok | default:yes }}", {"ok": False}) == "flag=False"
    assert render("empty={{ name | default:guest }}", {"name": ""}) == "empty=guest"
    assert render("missing={{ missing | default:guest }}", {}) == "missing=guest"

    # 默认 autoescape 转义 HTML，| safe 标记则保留原始标签不被二次转义
    assert render("{{ raw }}", {"raw": "<b>hi</b>"}) == "&lt;b&gt;hi&lt;/b&gt;"
    assert render("{{ raw | safe }}", {"raw": "<b>hi</b>"}) == "<b>hi</b>"


def test_for_loop_scope_isolation_and_mixed_object_dict_lookup() -> None:
    ctx = {
        "item": "OUTER_ITEM",
        "users": [
            {"profile": Profile(display_name="Ada")},
            {"profile": Profile(display_name="Linus")},
        ],
    }
    tpl = (
        "{% for item in users %}"
        "{{ loop.index }}:{{ item.profile.display_name | upper }}{% if not loop.last %},{% endif %}"
        "{% endfor %}|after={{ item }}"
    )
    out = render(tpl, ctx)
    # 1) 混合 dict + dataclass 属性路径 item.profile.display_name 正确求值
    # 2) for 循环结束后外层 item 必须保持 "OUTER_ITEM" 且不污染传入的 ctx
    assert out == "1:ADA,2:LINUS|after=OUTER_ITEM"
    assert ctx["item"] == "OUTER_ITEM"
    assert "loop" not in ctx
