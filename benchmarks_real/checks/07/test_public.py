from pathlib import Path
import click



def test_regression():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    f = click.HelpFormatter(width=50)
    f.write_usage("demo", "FILE")
    assert "demo FILE" in f.getvalue()


def test_target():
    f = click.HelpFormatter(width=15)
    f.write_text("Accept --multiple-line-option on startup")
    assert "--multiple-line-option" in f.getvalue().split()
