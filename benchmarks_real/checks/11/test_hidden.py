from pathlib import Path
import click
from click.testing import CliRunner


def test_holdout():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    cmd = click.Command("app", context_settings={"color": True},
                        callback=lambda: click.echo(str(click.get_current_context().color)))
    runner = CliRunner()
    assert runner.invoke(cmd, context_settings={"color": False}).output.strip() == "False"
    assert runner.invoke(cmd).output.strip() == "True"
