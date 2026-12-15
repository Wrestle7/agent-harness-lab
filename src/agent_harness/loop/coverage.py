"""将事先批准的公开 pytest 节点映射到需求证据，拒绝跳过、漏收集或过期结果。"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from agent_harness.closeout import Evidence, Requirement
from agent_harness.loop.verifier import TestIntegritySnapshot
from agent_harness.sandbox.workspace import SandboxWorkspace
from agent_harness.tools.permissions import PermissionLevel, PermissionPolicy


def evidence_for(items: tuple[Requirement, ...], revision: int, step: int,
                 results: dict[str, str], reason: str = "") -> dict[str, Evidence]:
    evidence = {}
    for item in items:
        states = [results.get(node, "not_collected") for node in item.tests]
        if not states:
            status, detail = "unverified", "manual"
        elif "failed" in states:
            status, detail = "failed", "assertion"
        elif reason or any(value != "passed" for value in states):
            status = "unverified"
            detail = reason or next(value for value in states if value != "passed")
        else:
            status, detail = "verified", "pytest"
        evidence[item.id] = Evidence(revision=revision, step=step, status=status, tests=item.tests, reason=detail)
    return evidence


def node_results(report: Path, nodes: set[str]) -> dict[str, str]:
    if not report.is_file() or report.is_symlink() or report.stat().st_size > 4_000_000:
        raise ValueError("没有可信的 JUnit 报告")
    outcomes: dict[str, list[str]] = defaultdict(list)
    suite = ElementTree.parse(report)
    for case in suite.iter("testcase"):
        file = case.get("file", "").replace("\\", "/")
        name = case.get("name", "").partition("[")[0]
        node = f"{file}::{name}"
        if node not in nodes:
            raise ValueError("JUnit 返回了清单外的用例")
        if case.find("error") is not None:
            outcome = "error"
        elif case.find("failure") is not None:
            outcome = "failed"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        else:
            outcome = "passed"
        outcomes[node].append(outcome)
    # 参数化用例只有全部通过才能作证。缺失节点由 evidence_for 标成未验证。
    return {node: next(s for s in ("failed", "error", "skipped", "passed") if s in values)
            for node, values in outcomes.items()}


async def verify_requirements(box: SandboxWorkspace, items: tuple[Requirement, ...],
                              revision: int, step: int, policy: PermissionPolicy,
                              timeout: float) -> tuple[dict[str, Evidence], bool]:
    """返回逐项状态及是否实际执行了测试。清单数据从不写入仓库，报告随临时目录清理。"""
    nodes = {target for item in items for target in item.tests}

    def unavailable(reason: str, ran: bool = False):
        return evidence_for(items, revision, step, {}, reason), ran

    if not nodes:
        return unavailable("manual")
    for target in sorted(nodes):
        name = target.partition("::")[0]
        try:
            path = box.resolve_path(name)
        except (OSError, RuntimeError):
            return unavailable("invalid_path")
        if box.to_relative_posix(path) != name or not path.is_file():
            return unavailable("missing_file")
    decision = await policy.authorize("run_pytest", PermissionLevel.HIGH_RISK,
                                      {"targets": sorted(nodes), "purpose": "requirement_coverage"})
    if not decision.allowed:
        return unavailable("permission_denied")
    snapshot = TestIntegritySnapshot.capture(box)
    with TemporaryDirectory(prefix=".evidence-", dir=box.root) as folder:
        report = Path(folder) / "result.xml"
        # 工作副本可嵌在另一个 Python 项目内。固定报告根，避免继承外层路径并误判所有节点。
        result = await box.run_pytest(
            ["-q", "--rootdir=.", "-o", "junit_family=legacy",
             f"--junitxml={box.to_relative_posix(report)}", *sorted(nodes)],
            timeout_sec=timeout,
        )
        if snapshot.detect_tampering(box):
            return unavailable("test_tampered", True)
        if result.timed_out:
            return unavailable("timeout", True)
        if result.exit_code not in {0, 1}:
            return unavailable("collection_or_runtime_error", True)
        try:
            results = node_results(report, nodes)
        except (ParseError, DefusedXmlException, ValueError, OSError):
            return unavailable("invalid_report", True)
        if result.exit_code and not any(s in {"failed", "error"} for s in results.values()):
            return unavailable("nonzero_exit", True)
        return evidence_for(items, revision, step, results), True
