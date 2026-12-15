import copy
import pickle

import click
from click._utils import Sentinel, UNSET


def test_identity():
    for clone in (copy.copy, copy.deepcopy):
        assert clone(click.Option(["--limit"])).default is UNSET
        for member in Sentinel:
            assert clone(member) is member


def test_pickle():
    option = click.Option(["--threshold"])
    assert pickle.loads(pickle.dumps(option)).default is UNSET
    for member in Sentinel:
        assert pickle.loads(pickle.dumps(member)) is member


def test_explicit():
    opt = click.Option(["--count"], default=0)
    for result in (copy.copy(opt), copy.deepcopy(opt), pickle.loads(pickle.dumps(opt))):
        assert result.default == 0
