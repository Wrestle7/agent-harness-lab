"""Tests for lightweight INI parser."""

from __future__ import annotations

import pytest

from src.errors import IniParseError
from src.parser import parse_ini


def test_basic_sections_and_comments() -> None:
    doc = """
    # top comment
    ; another comment
    [server]
    host = 127.0.0.1  # local host
    port = 8080
    """
    parsed = parse_ini(doc)
    assert parsed == {"server": {"host": "127.0.0.1", "port": "8080"}}


def test_preserves_hash_inside_double_quotes() -> None:
    doc = """
    [theme]
    primary = "#ff00aa"  # accent color
    title = "Hello #1 World"
    """
    parsed = parse_ini(doc)
    assert parsed["theme"]["primary"] == "#ff00aa"
    assert parsed["theme"]["title"] == "Hello #1 World"


def test_preserves_equals_signs_in_values() -> None:
    doc = """
    [database]
    dsn = "user=admin;password=s3cr3t=1"
    query = a=1&b=2
    """
    parsed = parse_ini(doc)
    assert parsed["database"]["dsn"] == "user=admin;password=s3cr3t=1"
    assert parsed["database"]["query"] == "a=1&b=2"


def test_rejects_malformed_line_without_equals() -> None:
    with pytest.raises(IniParseError):
        parse_ini("[app]\ninvalid_line_here\n")
