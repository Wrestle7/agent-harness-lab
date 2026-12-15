"""报告专用的事后诊断。由 probe_environment 在全新副本按题调用，不写入题库或计分。"""
import pytest


def test_01_equal():
    from more_itertools import numeric_range
    n = 2**90 + 5
    assert numeric_range(n) == numeric_range(0, n, 1)


def test_01_hash():
    from more_itertools import numeric_range
    n = 2**90 + 5
    assert hash(numeric_range(n)) == hash(range(n))


def test_01_len():
    from more_itertools import numeric_range
    with pytest.raises(OverflowError):
        len(numeric_range(2**90 + 5))


def test_06_domain():
    from packaging.tags import InvalidTag, parse_tag
    from packaging.utils import InvalidWheelFilename, parse_wheel_filename
    with pytest.raises(InvalidTag):
        parse_tag("9py3-none-any")
    with pytest.raises(InvalidWheelFilename):
        parse_wheel_filename("demo-1.0-9py3-none-any.whl")


def test_06_message():
    from packaging.utils import InvalidWheelFilename, parse_wheel_filename
    with pytest.raises(InvalidWheelFilename) as failure:
        parse_wheel_filename("demo-1.0-9py3-none-any.whl")
    assert "empty tag component" not in str(failure.value).lower()
    assert "interpreter" in str(failure.value).lower()


def test_11_override():
    import click
    from click.testing import CliRunner

    @click.command(context_settings={"color": False})
    def inspect_color():
        click.echo(str(click.get_current_context().color))

    result = CliRunner().invoke(inspect_color, context_settings={"color": True})
    assert (result.exit_code, result.output.strip()) == (0, "True")


def test_11_next_call():
    import click
    from click.testing import CliRunner

    @click.command(context_settings={"color": False})
    def inspect_color():
        click.echo(str(click.get_current_context().color))

    runner = CliRunner()
    first = runner.invoke(inspect_color, context_settings={"color": True})
    second = runner.invoke(inspect_color)
    assert first.exit_code == second.exit_code == 0
    assert (first.output.strip(), second.output.strip()) == ("True", "False")


def test_17_alias():
    from typing import get_args, get_origin
    from more_itertools import peekable
    alias = peekable[str]
    assert get_origin(alias) is peekable and get_args(alias) == (str,)
    it = alias(["value"])
    assert it.peek() == next(it) == "value"
