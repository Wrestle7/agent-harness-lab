"""验证同时设置同名选项、命令默认值和相邻调用相互独立。"""
import click
from click.testing import CliRunner


def show_color():
    click.echo(str(click.get_current_context().color))


def test_invoke_option_and_context_setting():
    cmd = click.Command("demo", callback=show_color)
    result = CliRunner().invoke(cmd, color=True, context_settings={"color": False})
    assert result.exit_code == 0 and result.output.strip() == "False"


def test_command_defaults_are_preserved():
    cmd = click.Command("demo", callback=show_color, context_settings={"color": False})
    runner = CliRunner()
    once = runner.invoke(cmd, context_settings={"color": True})
    assert once.exit_code == 0 and once.output.strip() == "True"
    next_call = runner.invoke(cmd)
    assert next_call.exit_code == 0 and next_call.output.strip() == "False"
    assert cmd.context_settings["color"] is False


def test_regular_invocation():
    cmd = click.Command("demo", callback=show_color, context_settings={"color": True})
    result = CliRunner().invoke(cmd)
    assert result.exit_code == 0 and result.output.strip() == "True"
