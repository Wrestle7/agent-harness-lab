"""Lightweight INI configuration parser.

Rules:
- Sections are declared as `[section_name]`; keys before any section go to `"DEFAULT"`.
- Blank lines and comment lines starting with `#` or `;` are ignored.
- Inline comments starting with `#` or `;` outside double quotes are stripped.
- Values may be wrapped in double quotes (which are stripped) and may contain `#` or `=`.
- Unquoted values may also contain `=` (only the first `=` separates key and value).
"""

from __future__ import annotations

from src.errors import IniParseError


def _strip_inline_comment(line: str) -> str:
    return line.split("#", 1)[0].strip()


def _unquote(value: str) -> str:
    trimmed = value.strip()
    if len(trimmed) >= 2 and trimmed[0] == '"' and trimmed[-1] == '"':
        return trimmed[1:-1]
    return trimmed


def parse_ini(text: str) -> dict[str, dict[str, str]]:
    """Parse INI text into a nested dict `{section: {key: value}}`."""
    result: dict[str, dict[str, str]] = {}
    current_section = "DEFAULT"

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue

        cleaned = _strip_inline_comment(stripped)
        if not cleaned:
            continue

        if cleaned.startswith("[") and cleaned.endswith("]"):
            sec_name = cleaned[1:-1].strip()
            if not sec_name:
                raise IniParseError(line_no, "empty section name")
            current_section = sec_name
            result.setdefault(current_section, {})
            continue

        parts = cleaned.split("=")
        if len(parts) != 2:
            raise IniParseError(line_no, f"expected key = value pair, got {cleaned!r}")

        key = parts[0].strip()
        if not key:
            raise IniParseError(line_no, "empty key name")
        value = _unquote(parts[1])
        result.setdefault(current_section, {})[key] = value

    return result
