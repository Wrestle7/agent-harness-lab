from pathlib import Path
import click
from click.testing import CliRunner


def test_regression():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    assert CliRunner().invoke(click.Command("app"), ["--help"]).exit_code == 0


def test_target():
    cmd = click.Command("demo", callback=lambda: click.echo(str(click.get_current_context().color)))
    r = CliRunner().invoke(cmd, context_settings={"color": True})
    assert r.exit_code == 0 and r.output.strip() == "True"
