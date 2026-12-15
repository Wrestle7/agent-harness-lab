import click
import pytest
from click.testing import CliRunner


def help_text(envvar, prefix=None):
    opt = click.Option(["--home-dir"], envvar=envvar, show_envvar=True)
    cmd = click.Command("demo", params=[opt])
    result = CliRunner().invoke(cmd, ["--help"], auto_envvar_prefix=prefix)
    assert result.exit_code == 0
    return result.output


def test_empty():
    assert help_text([]) == help_text(None)


def test_prefix():
    assert "WORK_HOME_DIR" in help_text([], "WORK")


@pytest.mark.parametrize("kind", [list, tuple])
def test_missing(kind):
    names = kind(["DEPLOY_ZONE", "APP_ZONE"])
    opt = click.Option(["--zone"], envvar=names, show_envvar=True, required=True)
    cmd = click.Command("demo", params=[opt])
    result = CliRunner().invoke(cmd, [], env={key: None for key in names})
    assert result.exit_code == 2
    assert repr(names) not in result.output
    assert result.output.index("'DEPLOY_ZONE'") < result.output.index("'APP_ZONE'")
