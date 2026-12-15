from pathlib import Path
import click
from click.testing import CliRunner


def test_regression():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    assert CliRunner().invoke(click.Command("go"), ["--help"]).exit_code == 0


def test_target():
    param = click.Option(["--town"], envvar=[], show_envvar=True)
    cmd = click.Command("go", params=[param])
    result = CliRunner().invoke(cmd, ["--help"], auto_envvar_prefix="WX")
    assert result.exit_code == 0 and "WX_TOWN" in result.output
