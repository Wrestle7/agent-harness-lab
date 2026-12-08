"""模板递归下降语法解析器：将 Token 列表构建为嵌套 AST。"""

from __future__ import annotations

from src.ast_nodes import AstNode, FilterCall, ForNode, IfBranch, IfNode, TextNode, VarNode
from src.lexer import Token, TokenKind


def _parse_var_expr(raw: str) -> VarNode:
    parts = [p.strip() for p in raw.split("|")]
    expr = parts[0]
    filters: list[FilterCall] = []
    for fspec in parts[1:]:
        if not fspec:
            continue
        if ":" in fspec:
            fname, farg = fspec.split(":", 1)
            arg = farg.strip().strip('"').strip("'")
            filters.append(FilterCall(name=fname.strip(), arg=arg))
        else:
            filters.append(FilterCall(name=fspec))
    return VarNode(expr=expr, filters=tuple(filters))


def parse(tokens: list[Token]) -> list[AstNode]:
    nodes, idx = _parse_block(tokens, 0, stop_tags=set())
    if idx != len(tokens):
        raise ValueError(f"Unexpected trailing token: {tokens[idx]}")
    return nodes


def _parse_block(
    tokens: list[Token],
    start: int,
    *,
    stop_tags: set[str],
) -> tuple[list[AstNode], int]:
    nodes: list[AstNode] = []
    idx = start
    while idx < len(tokens):
        tok = tokens[idx]
        if tok.kind == TokenKind.TEXT:
            nodes.append(TextNode(tok.value))
            idx += 1
            continue
        if tok.kind == TokenKind.VAR:
            nodes.append(_parse_var_expr(tok.value))
            idx += 1
            continue

        # TAG
        tag = tok.value
        head = tag.split()[0] if tag else ""
        if head in stop_tags:
            return nodes, idx

        if head == "if":
            cond = tag[2:].strip()
            branches: list[IfBranch] = []
            idx += 1
            body, idx = _parse_block(tokens, idx, stop_tags={"elif", "else", "endif"})
            branches.append(IfBranch(condition=cond, body=tuple(body)))

            while idx < len(tokens) and tokens[idx].kind == TokenKind.TAG:
                cur_tag = tokens[idx].value
                cur_head = cur_tag.split()[0]
                if cur_head == "else":
                    idx += 1
                    else_body, idx = _parse_block(tokens, idx, stop_tags={"endif"})
                    branches.append(IfBranch(condition=None, body=tuple(else_body)))
                    break
                if cur_head == "endif":
                    break
                # elif 分支未正确消费
                break

            if idx >= len(tokens) or tokens[idx].value != "endif":
                raise ValueError("Unclosed {% if %} block")
            idx += 1
            nodes.append(IfNode(branches=tuple(branches)))
            continue

        if head == "for":
            # 形如: for item in items
            rest = tag[3:].strip()
            if " in " not in rest:
                raise ValueError(f"Invalid for tag: {tag!r}")
            var_name, iter_expr = rest.split(" in ", 1)
            idx += 1
            body, idx = _parse_block(tokens, idx, stop_tags={"endfor"})
            if idx >= len(tokens) or tokens[idx].value != "endfor":
                raise ValueError("Unclosed {% for %} block")
            idx += 1
            nodes.append(ForNode(var_name=var_name.strip(), iterable_expr=iter_expr.strip(), body=tuple(body)))
            continue

        raise ValueError(f"Unknown template tag: {tag!r}")

    if stop_tags:
        raise ValueError(f"Expected closing tag {sorted(stop_tags)}")
    return nodes, idx
