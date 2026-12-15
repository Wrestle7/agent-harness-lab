import os
from contextlib import contextmanager

import click


@contextmanager
def terminal():
    # 在断网 Linux 沙盒使用真实伪终端，Click 会启用交互式进度显示。
    reader, writer = os.openpty()
    try:
        with os.fdopen(writer, "w") as output:
            yield output, reader
    finally:
        os.close(reader)


def test_iteration():
    with terminal() as (out, reader):
        with click.progressbar(range(7), file=out, show_pos=True, update_min_steps=3) as bar:
            assert list(bar) == list(range(7))
        assert bar.pos == 7 and bar.finished
        out.flush()
        assert b"7/7" in os.read(reader, 8192)


def test_manual():
    with terminal() as (out, reader):
        with click.progressbar(length=9, file=out, show_pos=True, update_min_steps=4) as bar:
            bar.update(1)
            out.flush()
            assert b"1/9" not in os.read(reader, 8192)
            bar.update(3)
            bar.update(5)
        assert bar.pos == 9
        out.flush()
        assert b"9/9" in os.read(reader, 8192)


def test_partial():
    with terminal() as (out, _):
        with click.progressbar(length=17, file=out, update_min_steps=4) as bar:
            bar.update(4)
            bar.update(2)
        assert bar.pos == 6
