from __future__ import annotations

import ast
import asyncio
from collections import Counter
from dataclasses import dataclass
from math import log
import os
from pathlib import Path
import re

from pydantic import BaseModel, ConfigDict, Field

from agent_harness.sandbox.workspace import DEFAULT_IGNORE_NAMES
from agent_harness.tools.permissions import PermissionLevel
from agent_harness.tools.registry import ToolOutput, ToolRegistry, ToolSpec
from agent_harness.tools.symbols import Module, SymbolGraph, extract_symbols

SKIP = DEFAULT_IGNORE_NAMES | {"test", "tests", "acceptance", "node_modules", "build", "dist",
                               "runs", "traces", "docs", ".agents", ".agent_harness", "examples"}
MODES = ("lexical", "map", "references", "hybrid")


def tokens(text: str):
    return re.findall(r"[a-z_][a-z_0-9]+", text.lower(), flags=re.ASCII)


@dataclass
class Document:
    words: Counter
    names: set[str]
    refs: Counter
    definitions: list[tuple[str, int]]
    uses: list[tuple[str, int]]
    parse_error: str = ""
    symbols: Module | None = None


def parse(path: Path, rel: str) -> Document:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    doc = Document(Counter(tokens(text)), set(tokens(rel)), Counter(), [], [])
    if path.suffix != ".py":
        return doc
    try:
        tree = ast.parse(text, filename=rel)
        doc.symbols = extract_symbols(tree, rel)
    except (SyntaxError, RecursionError, ValueError) as exc:
        doc.parse_error = f"{type(exc).__name__}，仅文本索引"
        return doc
    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            doc.definitions.append((node.name, node.lineno))
            doc.names.add(node.name.lower())
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            doc.uses.append((node.id, node.lineno))
        elif isinstance(node, ast.Attribute):
            doc.uses.append((node.attr, node.lineno))
        elif isinstance(node, ast.alias):
            doc.uses.append((node.name.split(".")[-1], node.lineno))
    doc.refs.update(word for name, _ in doc.uses for word in tokens(name))
    doc.definitions.sort(key=lambda pair: pair[1])
    doc.uses.sort(key=lambda pair: pair[1])
    return doc


class RepositoryIndex:
    """Python 定义、同名静态引用和词频。逐文件更新，未解析的文件保留文本检索。"""

    def __init__(self, root: Path, *, packages_only: bool = False):
        self.root = root.resolve(strict=True)
        self.packages_only = packages_only
        self.cache: dict[str, tuple[tuple[int, int, int], Document]] = {}
        self.docs: dict[str, Document] = {}
        self._graph: SymbolGraph | None = None
        self.limited = False

    def refresh(self):
        current = {}
        packages = []
        total = 0
        self.limited = False
        for base, dirs, files in os.walk(self.root, followlinks=False):
            folder = Path(base)
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith(".")
                             and (folder / d).resolve() == folder / d)
            if folder == self.root and self.packages_only:
                # src 布局下，仓库根目录里的辅助 Python 包不属于发行源码。
                packages = (["src"] if "src" in dirs else
                            [d for d in dirs if (folder / d / "__init__.py").is_file()])
                if packages:
                    dirs[:] = packages
            for name in sorted(files):
                path = folder / name
                source = path.suffix == ".py" and not name.startswith("test_")
                config = folder == self.root and path.suffix in (".toml", ".cfg", ".ini")
                if (not (source or config) or name in ("pytest.ini", "conftest.py")
                        or name.startswith(".") or path.resolve() != path or not path.is_file()):
                    continue
                if self.packages_only and source and folder == self.root and packages:
                    continue
                stat = path.stat()
                if stat.st_size > 1_000_000 or total + stat.st_size > 16_000_000 or len(current) >= 1200:
                    self.limited = True
                    continue
                total += stat.st_size
                rel = path.relative_to(self.root).as_posix()
                key = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
                if rel not in self.cache or self.cache[rel][0] != key:
                    self.cache[rel] = key, parse(path, rel)
                current[rel] = self.cache[rel][1]
        if current.keys() != self.docs.keys() or any(doc is not self.docs[p] for p, doc in current.items()):
            self._graph = None
        self.docs = current
        self.cache = {rel: self.cache[rel] for rel in current}
        return self

    @property
    def graph(self) -> SymbolGraph:
        if self._graph is None:
            self._graph = SymbolGraph([doc.symbols for doc in self.docs.values() if doc.symbols])
        return self._graph

    def _scores(self, prompt: str):
        query = set(tokens(prompt))
        docs = self.docs
        n = len(docs)
        avg = max(1.0, sum(doc.words.total() for doc in docs.values()) / max(1, n))
        idf = {}
        for term in sorted(query):
            freq = sum(term in doc.words for doc in docs.values())
            idf[term] = log((n + 1) / (freq + 0.5))
        scores = {}
        for file, doc in docs.items():
            words = doc.words
            lexical = sum(words[t] for t in query)
            definitions = sum(idf[t] for t in sorted(doc.names & query))
            references = sum(w * log(1 + doc.refs[t]) for t, w in idf.items())
            norm = 1.2 * (0.25 + 0.75 * words.total() / avg)
            bm25 = sum(w * words[t] * 2.2 / (words[t] + norm) for t, w in idf.items())
            scores[file] = (lexical, definitions, definitions + references, bm25 + definitions + references)
        return scores

    def rank(self, prompt: str, limit: int = 3) -> dict[str, list[str]]:
        scores = self._scores(prompt)
        result = {name: [f for f in sorted(scores, key=lambda f: (-scores[f][i], f))
                         if scores[f][i] > 0][:limit] for i, name in enumerate(MODES)}
        result["graph"], _ = self.graph.rank(prompt, {k: v[-1] for k, v in scores.items()}, limit)
        return result

    def describe(self, query: str, mode: str, limit: int):
        self.refresh()
        anchors = {}
        if mode == "graph" and query:
            scores = self._scores(query)
            paths, anchors = self.graph.rank(query, {k: v[-1] for k, v in scores.items()}, limit)
        elif query:
            scores = self._scores(query)
            i = MODES.index(mode)
            paths = [f for f in sorted(scores, key=lambda f: (-scores[f][i], f)) if scores[f][i] > 0][:limit]
        else:
            paths = sorted(self.docs)[:limit]
        terms = set(tokens(query))
        lines = []
        for path in paths:
            doc = self.docs[path]
            if mode == "graph":
                hits = sorted(anchors.get(path, []), key=lambda x: (-x[0], x[1].line))
                defs = [s for _, s in hits] or (doc.symbols.definitions if doc.symbols else [])
                for site in defs[:4]:
                    lines.append(f"{path}:{site.line}-{site.end} {site.name}")
                if not defs:
                    lines.append(f"{path} {doc.parse_error}".strip())
                for linked, _ in self.graph.edges.get(path, Counter()).most_common(2):
                    lines.append(f"  导入或引用 {linked}")
                continue
            defs = sorted(doc.definitions, key=lambda p: (p[0].lower() not in terms, p[1]))
            summary = ", ".join(f"{name}@{line}" for name, line in defs[:10])
            lines.append(f"{path}  {summary} {doc.parse_error}".rstrip())
        if not lines:
            lines.append("无符号命中，请结合实际测试和关键词检索。")
        if self.limited:
            lines.append("已达到索引容量，未覆盖所有文件。")
        return paths, "\n".join(lines)

    def references(self, symbol: str, limit: int, *, qualified: bool = False):
        self.refresh()
        if qualified:
            return self.graph.references(symbol, limit)
        found = []
        for tag in ("definitions", "uses"):
            for rel, doc in self.docs.items():
                for name, line in getattr(doc, tag):
                    if name == symbol:
                        found.append(f"{tag} {rel}:{line} {name}")
                        if len(found) == limit:
                            return "\n".join(found)
        return "\n".join(found) or "未找到同名静态引用"


class MapArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(default="", max_length=300)
    limit: int = Field(default=8, ge=1, le=30)


class ReferenceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=1, max_length=120)
    limit: int = Field(default=20, ge=1, le=60)


def register_index(registry: ToolRegistry, index: RepositoryIndex, mode: str):
    async def repo_map(args: MapArgs):
        _, text = await asyncio.to_thread(index.describe, args.query, mode, args.limit)
        return ToolOutput(content=text)

    async def references(args: ReferenceArgs):
        text = await asyncio.to_thread(index.references, args.symbol, args.limit, qualified=mode == "graph")
        return ToolOutput(content=text)

    registry.register(ToolSpec("repo_map", "按标识符查文件与定义行号，留空可看目录概况。",
                               MapArgs, PermissionLevel.READ_ONLY, repo_map))
    if mode in ("references", "hybrid", "graph"):
        detail = ("按模块.类.方法或短名称查 Python 定义、导入、调用者和被调用者。动态调用需复核。"
                  if mode == "graph" else "查 Python 同名定义和静态引用行号，需复核同名符号。")
        registry.register(ToolSpec("find_references", detail,
                                   ReferenceArgs, PermissionLevel.READ_ONLY, references))
