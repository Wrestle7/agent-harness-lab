from pathlib import Path
import click
from click.testing import CliRunner


def test_holdout():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    for names in (["TOWN_A1", "TOWN_B2"], ("TOWN_A1", "TOWN_B2")):
        param = click.Option(["--town"], envvar=names, show_envvar=True, required=True)
        result = CliRunner().invoke(click.Command("go", params=[param]))
        assert result.exit_code == 2
        assert "'TOWN_A1', 'TOWN_B2'" in result.output
