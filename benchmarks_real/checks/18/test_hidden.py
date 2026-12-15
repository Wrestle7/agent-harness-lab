from io import StringIO

import click


class Terminal(StringIO):
    def isatty(self):
        return True


def test_manual_completed_and_partial():
    for length, steps, expected, finished in [(9, (2, 3, 4), 9, True), (13, (2, 3), 5, False)]:
        target = Terminal()
        with click.progressbar(length=length, update_min_steps=16, file=target, show_pos=True) as bar:
            for step in steps:
                bar.update(step)
            assert bar.pos == 0
        assert bar.pos == expected
        assert bar.finished is finished
        assert f"{expected}/{length}" in target.getvalue()
        bar.render_finish()
        assert bar.pos == expected
