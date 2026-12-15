from pathlib import Path
import click



def test_holdout():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    for mode in ("usage", "dl"):
        f = click.HelpFormatter(width=17)
        words = "this-is-a-very-long-word anotherveryverylongword"
        if mode == "usage":
            f.write_usage("demo", words)
        else:
            f.write_dl([("--mode", words)])
        assert f.getvalue().split()[-2:] == words.split()
