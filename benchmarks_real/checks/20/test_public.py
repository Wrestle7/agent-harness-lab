from pathlib import Path
import pickle

import packaging
from packaging.requirements import Requirement


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    req = Requirement("library[extra]>=4")
    assert pickle.loads(pickle.dumps(req)) == req


def test_target():
    req = Requirement("library>=4")
    req.specifier.prereleases = True
    restored = pickle.loads(pickle.dumps(req))
    assert restored.specifier.prereleases is True
    assert restored.specifier.contains("4.1a1")
