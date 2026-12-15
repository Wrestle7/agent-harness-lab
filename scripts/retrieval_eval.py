"""离线比较文件排序方法。输入只用题面和起始仓库，参考改动在排名完成后才参与评分。"""
import argparse
import json
from pathlib import Path
from statistics import mean
import tempfile

from agent_harness.tools.repository import RepositoryIndex


def rank(repo: Path, prompt: str) -> dict[str, list[str]]:
    groups = RepositoryIndex(repo, packages_only=True).refresh().rank(prompt)
    return dict(lexical=groups["lexical"], repo_map=groups["map"],
                ast_refs=groups["references"], hybrid=groups["hybrid"], graph=groups["graph"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", type=Path)
    suite = parser.parse_args().suite.resolve()
    rankings = {}
    for repo in sorted(suite.iterdir()):
        if repo.is_dir():
            task = json.loads((repo / "task.json").read_text(encoding="utf8"))
            # 去掉所有任务共用的验收指令，避免 pytest 成为伪查询词。
            prompt = task["prompt"].partition(" 请定位并修改实现，")[0]
            rankings[task["task_id"]] = rank(repo, prompt)
    verified = (suite.parent / "verification.jsonl").read_text(encoding="utf8").splitlines()
    gold = {r["id"]: set(r["changed"]) for r in map(json.loads, verified)}
    metrics = score_rankings(rankings, gold)
    for name, values in metrics.items():
        print(name, values)
    with tempfile.NamedTemporaryFile("w", dir=suite.parent, prefix="retrieval-", suffix=".json",
                                     encoding="utf8", delete=False) as out:
        json.dump(dict(metrics=metrics, rankings=rankings), out, indent=2)
        print(out.name)


def score_rankings(rankings, gold):
    if not gold or rankings.keys() != gold.keys():
        raise ValueError("请先完成该批任务的参考修复验证")
    methods = set(next(iter(rankings.values())))
    core = {"lexical", "repo_map", "ast_refs", "hybrid"}
    for key, groups in rankings.items():
        if not gold[key] or set(groups) != methods or methods not in (core, core | {"graph"}):
            raise ValueError("缺少实现路径或候选组")
        if any(len(paths) > 3 or len(paths) != len(set(paths)) for paths in groups.values()):
            raise ValueError("候选列表重复或超过前三名")
    metrics = {}
    for name in next(iter(rankings.values())):
        top1 = sum(bool(set(groups[name][:1]) & gold[k]) for k, groups in rankings.items())
        recall = mean(len(set(groups[name]) & gold[k]) / len(gold[k])
                      for k, groups in rankings.items())
        empty = sum(not groups[name] for groups in rankings.values())
        metrics[name] = dict(top1_hits=top1, total=len(gold), macro_recall_at_3=recall, empty=empty)
    return metrics


if __name__ == "__main__":
    main()
