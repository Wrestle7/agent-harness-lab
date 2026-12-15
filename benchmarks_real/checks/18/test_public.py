from io import StringIO
from pathlib import Path

import click


class Terminal(StringIO):
    def isatty(self):
        return True


def test_regression():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    with click.progressbar(length=6, file=StringIO(), update_min_steps=3) as bar:
        bar.update(3)
        bar.update(3)
    assert bar.pos == 6


def test_target():
    with click.progressbar(range(11), file=Terminal(), update_min_steps=4) as bar:
        for _ in bar:
            pass
    assert bar.pos == 11 and bar.finished
