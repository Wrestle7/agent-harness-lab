from pathlib import Path
import packaging
import pytest
from packaging.markers import Marker, InvalidMarker
from packaging.requirements import InvalidRequirement, Requirement


def test_holdout():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    from packaging.metadata import Metadata, InvalidMetadata
    record = 'Metadata-Version: 2.1\nName: pkg\nVersion: 2.0\nRequires-Dist: util; os_name == "a\\\\b"\n'
    with pytest.raises(InvalidMetadata):
        Metadata.from_email(record, validate=False).as_rfc822()
    with pytest.raises(InvalidMarker):
        Marker(r"os_name == 'x\\y'")
