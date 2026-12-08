"""模板词法分析器：将模板字符串切分为 TEXT / VAR / TAG 词元流（忽略 {# ... #} 注释）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class TokenKind(StrEnum):
    TEXT = "text"
    VAR = "var"
    TAG = "tag"


@dataclass(frozen=True)
class Token:
    kind: TokenKind
    value: str


_TOKEN_RE = re.compile(r"(\{\{.*\}\}|\{%.*%\})")


def tokenize(template: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0
    for match in _TOKEN_RE.finditer(template):
        if match.start() > pos:
            tokens.append(Token(TokenKind.TEXT, template[pos : match.start()]))
        raw = match.group(0)
        if raw.startswith("{{"):
            tokens.append(Token(TokenKind.VAR, raw[2:-2].strip()))
        elif raw.startswith("{%"):
            tokens.append(Token(TokenKind.TAG, raw[2:-2].strip()))
        pos = match.end()
    if pos < len(template):
        tokens.append(Token(TokenKind.TEXT, template[pos:]))
    return tokens
