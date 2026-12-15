from pathlib import Path
import click
import copy
import pickle
from click._utils import UNSET, Sentinel


def test_regression():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    assert copy.copy(click.Option(["--count"], default=4)).default == 4


def test_target():
    opt = click.Option(["--label"])
    assert copy.deepcopy(opt).default is UNSET
    assert pickle.loads(pickle.dumps(opt)).default is UNSET
