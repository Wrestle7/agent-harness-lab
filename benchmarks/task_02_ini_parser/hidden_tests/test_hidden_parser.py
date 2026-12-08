"""Hidden holdout tests for task_02_ini_parser."""

from src.parser import parse_ini


def test_hidden_multiple_equals_and_inline_comment_after_quotes() -> None:
    doc = """
    [oauth]
    redirect = "https://example.com/cb?state=abc=123#frag" ; trailing semicolon comment
    token = "k1=v1=v2"  # hash comment
    raw_expr = x=10=20
    """
    parsed = parse_ini(doc)
    assert parsed["oauth"]["redirect"] == "https://example.com/cb?state=abc=123#frag"
    assert parsed["oauth"]["token"] == "k1=v1=v2"
    assert parsed["oauth"]["raw_expr"] == "x=10=20"
