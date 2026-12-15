"""Python 静态符号关系。只读 AST，不导入或执行待分析的包。"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from importlib.util import resolve_name
from math import log1p
from pathlib import PurePosixPath
import re


def module_name(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if len(parts) > 1 and parts[0] == "src":
        parts.pop(0)
    if len(parts) > 1 and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


@dataclass(frozen=True, slots=True)
class Site:
    name: str
    path: str
    line: int
    end: int


@dataclass(frozen=True, order=True, slots=True)
class Ref:
    path: str
    line: int
    kind: str
    caller: str


@dataclass
class Module:
    definitions: list[Site] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    links: set[tuple[str, Ref]] = field(default_factory=set)


class _Scope(ast.NodeVisitor):
    """先找出当前作用域的绑定，参数和局部变量会遮蔽模块导入。"""

    def __init__(self, package: str, owner: str, nodes, args=None):
        self.owner = owner
        self.is_class = False
        self.package = package
        self.names: dict[str, str | None] = {}
        self.imports: list[tuple[str, int]] = []
        if args:
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
                if arg:
                    self.names[arg.arg] = None
        for node in nodes:
            self.visit(node)

    def bind(self, name, target):
        if name in self.names and self.names[name] != target:
            self.names[name] = None
        else:
            self.names[name] = target

    def visit_Import(self, node):
        for item in node.names:
            prefix = item.name.split(".")[0]
            self.bind(item.asname or prefix, item.name if item.asname else prefix)
            self.imports.append((item.name, item.lineno))

    def visit_ImportFrom(self, node):
        try:
            source = resolve_name("." * node.level + (node.module or ""), self.package)
        except ImportError:
            return
        for item in node.names:
            if item.name != "*":
                target = source + "." + item.name
                self.bind(item.asname or item.name, target)
                self.imports.append((target, item.lineno))

    def visit_FunctionDef(self, node):
        self.bind(node.name, self.owner + "." + node.name)

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.bind(node.id, None)

    def visit_Lambda(self, node):
        pass

    # 推导式的局部绑定不应污染外层作用域。
    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = visit_Lambda


class _Reader(ast.NodeVisitor):
    def __init__(self, tree: ast.Module, path: str):
        self.path = path
        self.name = module_name(path)
        self.package = self.name if path.endswith("__init__.py") else self.name.rpartition(".")[0]
        self.data = Module()
        self.scopes: list[_Scope] = []
        self._body(tree.body, self.name)

    def _body(self, body, owner, args=None, *, is_class=False, receiver=None):
        scope = _Scope(self.package, owner, body, args)
        if receiver:
            scope.names[receiver] = self.scopes[-1].owner
        self.scopes.append(scope)
        scope.is_class = is_class
        if owner == self.name:
            self.data.aliases = {owner + "." + k: v for k, v in scope.names.items()
                                 if v and v != owner + "." + k}
        for target, line in scope.imports:
            self.data.links.add((target, Ref(self.path, line, "import", owner)))
        for node in body:
            self.visit(node)
        self.scopes.pop()

    def visit_FunctionDef(self, node):
        name = self.scopes[-1].owner + "." + node.name
        self.data.definitions.append(Site(name, self.path, node.lineno, node.end_lineno or node.lineno))
        for expr in node.decorator_list:
            self.visit(expr)
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                self.visit(base)
            self._body(node.body, name, is_class=True)
            return
        self.visit(node.args)
        if node.returns:
            self.visit(node.returns)
        params = [*node.args.posonlyargs, *node.args.args]
        receiver = None
        if (params and self.scopes[-1].is_class and params[0].arg in {"self", "cls"}
                and not any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in node.decorator_list)):
            receiver = params[0].arg
        self._body(node.body, name, node.args, receiver=receiver)

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def _use(self, node, kind):
        attrs = []
        root = node
        while isinstance(root, ast.Attribute):
            attrs.append(root.attr)
            root = root.value
        if not isinstance(root, ast.Name):
            self.visit(root)
            return
        for scope in reversed(self.scopes):
            if scope is not self.scopes[-1] and scope.is_class:
                continue
            if root.id in scope.names:
                target = scope.names[root.id]
                if target:
                    qualified = ".".join([target, *reversed(attrs)])
                    ref = Ref(self.path, node.lineno, kind, self.scopes[-1].owner)
                    self.data.links.add((qualified, ref))
                return

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load):
            self._use(node, "read")

    visit_Attribute = visit_Name

    def visit_Call(self, node):
        if isinstance(node.func, (ast.Attribute, ast.Name)):
            self._use(node.func, "call")
        else:
            self.visit(node.func)
        for arg in (*node.args, *node.keywords):
            self.visit(arg)

    # 未分析匿名函数或推导式内部的独立绑定，宁可不报这类静态引用。
    def visit_Lambda(self, node):
        pass

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = visit_Lambda


def extract_symbols(tree: ast.Module, path: str) -> Module:
    return _Reader(tree, path).data


class SymbolGraph:
    """沿显式导入和再导出链接到唯一的定义，同名冲突保留候选，绝不猜测动态分派。"""

    def __init__(self, modules: list[Module]):
        self.defs: dict[str, list[Site]] = defaultdict(list)
        self.aliases = {}
        self.refs: dict[str, set[Ref]] = defaultdict(set)
        self.edges: dict[str, Counter] = defaultdict(Counter)
        self.outgoing: dict[str, set[tuple[int, str]]] = defaultdict(set)
        for mod in modules:
            for site in mod.definitions:
                self.defs[site.name].append(site)
            for alias, target in mod.aliases.items():
                if alias in self.aliases and self.aliases[alias] != target:
                    self.aliases[alias] = None
                else:
                    self.aliases[alias] = target
        for mod in modules:
            for name, ref in sorted(mod.links):
                key = self.resolve(name)
                if key is None:
                    continue
                self.refs[key].add(ref)
                path = self.defs[key][0].path
                if ref.kind == "call":
                    self.outgoing[ref.caller].add((ref.line, key))
                if ref.path != path:
                    self.edges[ref.path][path] += {"call": 3, "import": 1, "read": 1}[ref.kind]

    def resolve(self, name: str) -> str | None:
        seen = set()
        for _ in range(12):
            if name in seen:
                return None
            seen.add(name)
            if name in self.defs:
                return name if len(self.defs[name]) == 1 and name not in self.aliases else None
            prefix = name
            while prefix and prefix not in self.aliases:
                prefix = prefix.rpartition(".")[0]
            if not prefix or not (target := self.aliases[prefix]):
                return None
            name = target + name[len(prefix):]
        return None

    def references(self, symbol: str, limit: int) -> str:
        key = self.resolve(symbol)
        if key is None:
            choices = [s for name in sorted(self.defs) if name == symbol or name.endswith("." + symbol)
                       for s in self.defs[name]]
            if not choices:
                return "没有可静态解析的定义。可用 grep 检查动态绑定。"
            if len(choices) != 1:
                return "存在同名定义，需指定限定名，未合并引用。\n" + "\n".join(
                    f"{site.path}:{site.line} {site.name}" for site in choices[:limit])
            key = choices[0].name
        target = self.defs[key][0]
        lines = [f"def {target.path}:{target.line}-{target.end} {key}"]
        for use in sorted(self.refs[key], key=lambda ref: (ref.kind != "call", ref)):
            lines.append(f"{use.kind} {use.path}:{use.line} {use.caller} -> {key}")
        for line, called in sorted(self.outgoing[key]):
            site = self.defs[called][0]
            lines.append(f"calls {site.path}:{site.line} {key}@{line} -> {called}")
        return "\n".join(lines[:limit])

    def rank(self, query: str, weights: dict[str, float], limit: int):
        # 完整标识符和带类名的查询优先于普通词频，再沿跨文件引用扩展一跳。
        names = set(re.findall(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", query, flags=re.ASCII))
        exact = {word for name in names for word in name.split(".") if len(word) > 1}
        qualified = {key for name in names if "." in name and (key := self.resolve(name))}
        scores = Counter(weights)
        anchors = defaultdict(list)
        for key, sites in self.defs.items():
            short = key.rsplit(".", 1)[-1]
            if not (key in qualified or short in exact):
                continue
            priority = 3 if key in qualified else 2 if any(
                "." in n and key.endswith("." + n) for n in names) else 1
            for site in sites:
                anchors[site.path].append((priority, site))
        for path, hits in anchors.items():
            scores[path] += 8 * max(p for p, _ in hits) + 2 * log1p(len(hits))
            # 与命中符号直接相连的调用优先于同文件中无关函数引入的依赖。
            related = set()
            for _, site in hits:
                for caller in (site.name, site.name + ".__init__", site.name + ".__call__"):
                    for _, target in self.outgoing.get(caller, ()):
                        destination = self.defs[target][0]
                        if destination.path != path:
                            related.add(destination.path)
            for other in sorted(related):
                scores[other] += 6 / len(related) ** 0.5
        spread = Counter()
        for path, value in scores.items():
            if value <= 0:
                continue
            links = self.edges.get(path, {})
            total = sum(links.values())
            for other, strength in links.items():
                spread[other] += 0.4 * value * strength / total
        scores.update(spread)
        paths = sorted((p for p, val in scores.items() if val > 0), key=lambda p: (-scores[p], p))[:limit]
        return paths, anchors
