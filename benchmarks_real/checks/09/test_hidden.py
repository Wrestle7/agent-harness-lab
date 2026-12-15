from pathlib import Path
import click
import copy
import pickle
from click._utils import UNSET, Sentinel


def test_holdout():
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    for item in Sentinel:
        assert copy.copy(item) is item
        assert copy.deepcopy(item) is item
        assert pickle.loads(pickle.dumps(item)) is item
