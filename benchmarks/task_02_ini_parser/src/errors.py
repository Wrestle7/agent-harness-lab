"""Custom exceptions for INI parsing."""

from __future__ import annotations


class IniParseError(ValueError):
    """Raised when an INI document contains malformed syntax."""

    def __init__(self, line_no: int, message: str) -> None:
        super().__init__(f"Line {line_no}: {message}")
        self.line_no = line_no
