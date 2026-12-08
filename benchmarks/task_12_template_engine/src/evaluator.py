"""模板 AST 求值与渲染引擎。"""

from __future__ import annotations

from typing import Any

from src.ast_nodes import AstNode, ForNode, IfNode, TextNode, VarNode
from src.filters import apply_filters
from src.lexer import tokenize
from src.parser import parse


def resolve_path(context: dict[str, Any], expr: str) -> Any:
    """支持点分路径查询（兼容 dict 键与对象属性混合嵌套，缺失返回 None）。"""
    parts = [p.strip() for p in expr.split(".") if p.strip()]
    if not parts:
        return None
    cur: Any = context
    for part in parts:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _eval_condition(context: dict[str, Any], condition: str) -> bool:
    cond = condition.strip()
    if cond.startswith("not "):
        return not _eval_condition(context, cond[4:])
    if "==" in cond:
        left_s, right_s = cond.split("==", 1)
        left = resolve_path(context, left_s.strip())
        right_raw = right_s.strip()
        if (right_raw.startswith('"') and right_raw.endswith('"')) or (
            right_raw.startswith("'") and right_raw.endswith("'")
        ):
            right: Any = right_raw[1:-1]
        elif right_raw.isdigit():
            right = int(right_raw)
        else:
            right = resolve_path(context, right_raw)
        return left == right
    return bool(resolve_path(context, cond))


def _render_nodes(nodes: list[AstNode] | tuple[AstNode, ...], context: dict[str, Any], *, autoescape: bool) -> str:
    chunks: list[str] = []
    for node in nodes:
        if isinstance(node, TextNode):
            chunks.append(node.text)
        elif isinstance(node, VarNode):
            val = resolve_path(context, node.expr)
            chunks.append(apply_filters(val, node.filters, autoescape=autoescape))
        elif isinstance(node, IfNode):
            for branch in node.branches:
                if branch.condition is None or _eval_condition(context, branch.condition):
                    chunks.append(_render_nodes(branch.body, context, autoescape=autoescape))
                    break
        elif isinstance(node, ForNode):
            iterable = resolve_path(context, node.iterable_expr) or []
            items_list = list(iterable)
            for idx, item in enumerate(items_list, start=1):
                context[node.var_name] = item
                context["loop"] = {"index": idx, "first": idx == 1, "last": idx == len(items_list)}
                chunks.append(_render_nodes(node.body, context, autoescape=autoescape))
    return "".join(chunks)


def render(template: str, context: dict[str, Any], *, autoescape: bool = True) -> str:
    """将模板字符串与上下文渲染为最终文本。"""
    tokens = tokenize(template)
    ast = parse(tokens)
    return _render_nodes(ast, context, autoescape=autoescape)
