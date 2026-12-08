"""模板抽象语法树（AST）节点定义。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FilterCall:
    name: str
    arg: str | None = None


@dataclass(frozen=True)
class TextNode:
    text: str


@dataclass(frozen=True)
class VarNode:
    expr: str
    filters: tuple[FilterCall, ...] = ()


@dataclass(frozen=True)
class IfBranch:
    condition: str | None  # None 表示 else 分支
    body: tuple[AstNode, ...]


@dataclass(frozen=True)
class IfNode:
    branches: tuple[IfBranch, ...]


@dataclass(frozen=True)
class ForNode:
    var_name: str
    iterable_expr: str
    body: tuple[AstNode, ...]


AstNode = TextNode | VarNode | IfNode | ForNode
