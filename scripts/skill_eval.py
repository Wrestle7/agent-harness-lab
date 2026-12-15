"""离线检查项目技能。只调用真实只读工具，不请求模型或把工具测试算作解题通过。"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from agent_harness.evals.runner import load_benchmark_tasks
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import ToolCall
from agent_harness.tools import create_builtin_registry
from agent_harness.tools.permissions import DenyHighRiskPolicy
from agent_harness.tools.skills import discover_skills, read_skill, register_skills, select_skills


async def load(registry, name: str, reference=None):
    args = {"name": name, "reference": reference}
    call = ToolCall(id=uuid4().hex, name="load_skill", arguments_raw=json.dumps(args))
    result = await registry.execute(call, permission_policy=DenyHighRiskPolicy())
    if not result.ok:
        raise RuntimeError(f"技能载入失败 {name} {reference} {result.error_type}")
    return result.content


async def check_task(task, library: Path):
    with SandboxWorkspace(task.repo_path) as box:
        shutil.copytree(library, box.root / ".agents/skills")
        entries = discover_skills(box.root)
        chosen = select_skills(entries, task.prompt)
        full = register_skills(create_builtin_registry(box), entries)
        registry = create_builtin_registry(box)
        short = register_skills(registry, chosen)
        if bool(registry.get("load_skill")) != bool(chosen):
            raise ValueError("无命中时不应提供技能工具")
        bodies = notes = 0
        for name, item in entries.items():
            body = read_skill(item.path)[1]
            if body in full or body in short:
                raise ValueError("技能正文提前进入目录")
            if name not in chosen:
                continue
            response = await load(registry, name)
            if body not in response:
                raise ValueError("实际加载的正文与所选技能不同")
            bodies += 1
            for key, digest in item.references:
                raw = (item.path.parent / "references" / key).read_bytes()
                expected = raw.decode("utf-8-sig").strip()
                if (hashlib.sha256(raw).hexdigest() != digest or key not in response
                        or expected in full or expected in short or expected in response):
                    raise ValueError("附录违反按需读取约定")
                if expected not in await load(registry, name, key):
                    raise ValueError("实际载入的附录不一致")
                notes += 1
        if box.changes:
            raise ValueError("读取技能改变了仓库")
        return dict(discovered=len(entries), matched=list(chosen), catalog_chars=len(full),
                    matched_chars=len(short), body_checks=bodies, reference_checks=notes)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", type=Path)
    parser.add_argument("--library", type=Path, default=Path("examples/project/skills"))
    args = parser.parse_args()
    tasks = load_benchmark_tasks(args.suite)
    if not tasks or not discover_skills(args.library.parent):
        parser.error("需要实际任务与项目技能目录")
    rows = {t.task_id: await check_task(t, args.library) for t in tasks}
    summary = {key: sum(row[key] for row in rows.values()) for key in
               ("catalog_chars", "matched_chars", "body_checks", "reference_checks")}
    summary.update(tasks=len(rows), no_match=sum(not row["matched"] for row in rows.values()))
    Path("runs").mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", prefix="skill-probe-", suffix=".json",
                                     dir="runs", delete=False) as out:
        json.dump(dict(summary=summary, tasks=rows), out, indent=2)
        print(out.name)
    print(summary)


if __name__ == "__main__":
    asyncio.run(main())
