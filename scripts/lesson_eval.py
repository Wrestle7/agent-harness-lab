"""不调用模型，核对经验在真实任务上的命中、来源排除以及单条停用。"""
import argparse
import json
from pathlib import Path
import tempfile

from agent_harness.evals.runner import load_benchmark_tasks
from agent_harness.memory import LightweightMemoryManager
from agent_harness.memory.ablation import ablated_lesson, reviewed_bank
from agent_harness.sandbox import SandboxWorkspace


def probe(suite: Path, active: Path, retired: Path):
    bank = reviewed_bank(active)
    removed = ablated_lesson(active, retired)
    modes = {key: LightweightMemoryManager(memory_file=path, tag_pairs=True)
             for key, path in (("active", active), ("retired", retired))}
    targets = {}
    for task in load_benchmark_tasks(suite):
        row = {}
        with SandboxWorkspace(task.repo_path) as box:
            for name, manager in modes.items():
                data = manager.load_for_task(repo_root=box.root, task=task.prompt, repo_label=task.task_id)
                ids = [item.lesson.id for item in data.selected_lessons]
                if any(bank[key].source_task == task.task_id for key in ids):
                    raise ValueError("同题经验泄漏")
                if name == "retired" and (removed in ids or removed not in data.inactive_ids):
                    raise ValueError("停用经验仍被检索或状态未记录")
                row[name] = ids
                if name == "active":
                    row["excluded"] = data.source_excluded_ids
        targets[task.task_id] = row
    if not targets:
        raise ValueError("缺少任务")
    return dict(retired=removed, sources={key: row.source_task for key, row in bank.items()}, tasks=targets)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", type=Path)
    parser.add_argument("active", type=Path)
    parser.add_argument("retired", type=Path)
    args = parser.parse_args()
    data = probe(args.suite, args.active, args.retired)
    for key, row in data["tasks"].items():
        if any(row.values()):
            print(key, row)
    Path("runs").mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", prefix="recall-", suffix=".json",
                                     dir="runs", delete=False) as out:
        json.dump(data, out, indent=2)
        print(out.name)


if __name__ == "__main__":
    main()
