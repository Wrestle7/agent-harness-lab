"""Hidden holdout tests for task_10_mini_orm_query."""

from src.aggregator import AggSpec
from src.expressions import gt, le
from src.query import Query


def test_hidden_multi_null_sorting_and_empty_group_agg() -> None:
    rows = [
        {"k": "a", "v": None, "tag": "x"},
        {"k": "b", "v": 10, "tag": "x"},
        {"k": "c", "v": 30, "tag": "y"},
        {"k": "d", "v": None, "tag": "z"},
    ]
    base = Query(rows)
    q1 = base.filter(le("v", 20))
    q2 = base.order_by("v", desc=True).order_by("k")

    assert [r["k"] for r in q1.execute()] == ["b"]
    assert [r["k"] for r in q2.execute()] == ["c", "b", "a", "d"]

    grouped = (
        base.group_by(
            "tag",
            aggs=[
                AggSpec("cnt", "count", "v"),
                AggSpec("avg", "avg", "v"),
            ],
        )
        .having(gt("cnt", 0))
        .order_by("avg", desc=True)
        .offset(1)
        .limit(1)
        .execute()
    )
    assert len(grouped) == 1
    assert grouped[0]["tag"] == "x"
    assert grouped[0]["avg"] == 10.0
