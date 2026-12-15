"""探索助手只能引用自己实际看过的位置。父对话不复制原始搜索内容。"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent_harness.sandbox.workspace import PathViolationError, SandboxWorkspace
from agent_harness.schemas import ToolCall


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: str = Field(pattern=r"^E[1-9][0-9]?$")
    reason: str = Field(min_length=1, max_length=180)


class Brief(BaseModel):
    model_config = ConfigDict(extra="forbid")
    findings: list[Finding] = Field(max_length=3)
    check: str = Field(default="", max_length=200)


@dataclass(frozen=True)
class Evidence:
    path: str
    start: int
    end: int
    source: str
    call_id: str

    @property
    def location(self):
        return f"{self.path}:{self.start}" + (f"-{self.end}" if self.start != self.end else "")


class EvidenceBook:
    def __init__(self, box: SandboxWorkspace):
        self.box = box
        self.items: dict[str, Evidence] = {}
        self.ids: dict[str, str] = {}

    def _source(self, name: str):
        if len(name) > 220 or not name.isprintable() or Path(name).is_absolute():
            return None
        try:
            file = self.box.resolve_path(name, must_exist=True)
            path = self.box.to_relative_posix(file)
            if not file.is_file() or file.stat().st_size > 1_000_000 or len(path) > 220:
                return None
            return path, file.read_text(encoding="utf8", errors="replace").splitlines()
        except (OSError, PathViolationError):
            return None

    def _register(self, evidence: Evidence):
        key = self.ids.get(evidence.location)
        if key:
            return key
        if len(self.items) >= 36:
            return None
        key = f"E{len(self.items) + 1}"
        self.items[key] = evidence
        self.ids[evidence.location] = key
        return key

    def observe(self, call: ToolCall, visible: str) -> list[str]:
        # 只看送到子模型的完整行。再次比对工作区，避免把工具输出中的任意文本当成真实位置。
        found = []
        if call.name == "read_file":
            obj = json.loads(call.arguments_raw)
            source = self._source(obj.get("path", ""))
            if source:
                path, lines = source
                start, end = 0, 0
                for line in visible.splitlines():
                    match = re.fullmatch(r"L([0-9]{1,9}): (.*)", line)
                    if not match:
                        continue
                    number = int(match[1])
                    if not 1 <= number <= len(lines) or lines[number - 1] != match[2]:
                        continue
                    if start and number != end + 1:
                        found.append(Evidence(path, start, end, call.name, call.id))
                        start = 0
                    start, end = start or number, number
                if start:
                    found.append(Evidence(path, start, end, call.name, call.id))
        elif call.name == "grep":
            inspected = set()
            for line in visible.splitlines():
                match = re.fullmatch(r"([^:\n]+):([0-9]{1,9}): (.*)", line)
                if not match or match[1] in inspected:
                    continue
                if len(inspected) == 5:
                    break
                inspected.add(match[1])
                source = self._source(match[1])
                if source:
                    path, lines = source
                    n = int(match[2])
                    if 1 <= n <= len(lines) and lines[n - 1].strip() == match[3]:
                        found.append(Evidence(path, n, n, call.name, call.id))
        return [key for item in found if (key := self._register(item))]

    def handoff(self, text: str):
        # 不信任自由文本中的路径。模型只能选择已登记编号，解释仍是待验证的假设。
        raw = text.strip()
        if raw.startswith(("```json\n", "```\n")) and raw.endswith("```"):
            raw = raw.partition("\n")[2][:-3].strip()
        try:
            brief = Brief.model_validate_json(raw)
        except ValidationError:
            brief = None
        rejected = 0
        refs = {}
        if brief:
            for finding in brief.findings:
                if finding.evidence not in self.items:
                    rejected += 1
                else:
                    refs.setdefault(finding.evidence, " ".join(finding.reason.split()))
        fallback = ""
        if not refs:
            fallback = "invalid_brief" if brief is None else "no_valid_citation"
            for key in sorted(self.items, key=lambda k: self.items[k].source != "read_file")[:3]:
                refs[key] = ""
        lines = []
        delivered = {}
        for key, note in refs.items():
            ev = self.items[key]
            line = f"[{key}] {ev.location}"
            if note:
                line += "  假设 " + note
            if sum(len(t) + 1 for t in lines) + len(line) > 1200:
                break
            lines.append(line)
            delivered[key] = dict(path=ev.path, first=ev.start, last=ev.end,
                                  tool=ev.source, call_id=ev.call_id)
        if brief and not fallback and brief.check:
            remaining = 1200 - sum(len(t) + 1 for t in lines)
            if remaining >= 30:
                lines.append(("待验证 " + " ".join(brief.check.split()))[:remaining])
        return "\n".join(lines), dict(observed=len(self.items), cited=delivered, rejected=rejected,
                                      fallback=fallback, verified_count=0 if fallback else len(delivered))
