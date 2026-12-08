"""Hidden holdout tests for task_12_template_engine."""

from dataclasses import dataclass
from src.evaluator import render


@dataclass
class Box:
    label: str


def test_hidden_nested_for_loops_and_multiple_elifs() -> None:
    tpl = (
        "{# header comment #}"
        "{% for grp in groups %}"
        "[{{ grp.title }}:"
        "{% for x in grp.items %}"
        "{% if x == 0 %}Z{% elif x == 1 %}O{% else %}{{ x | default:none }}{% endif %}"
        "{% endfor %}]"
        "{% endfor %}"
        "|outer={{ x }}|raw={{ tag | safe }}|esc={{ tag }}"
    )
    ctx = {
        "x": "SAFE_OUTER",
        "tag": '<a href="x">',
        "groups": [
            {"title": "G1", "items": [0, 1, 2]},
            {"title": "G2", "items": ["", 0]},
        ],
    }
    out = render(tpl, ctx)
    assert out == '[G1:ZO2][G2:noneZ]|outer=SAFE_OUTER|raw=<a href="x">|esc=&lt;a href=&quot;x&quot;&gt;'
    assert ctx["x"] == "SAFE_OUTER"
    assert render("{{ box.label | trim | lower }}", {"box": Box(label="  Hi  ")}) == "hi"
