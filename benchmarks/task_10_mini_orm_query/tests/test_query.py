"""内存查询引擎全链路测试：空值安全、聚合、NULLS LAST、不可变分支与 HAVING/OFFSET/LIMIT。"""

from src.aggregator import AggSpec
from src.expressions import and_, eq, ge, gt, lt, not_
from src.query import Query


SAMPLE_ORDERS = [
    {"id": 1, "dept": "eng", "amount": 100, "rating": 5},
    {"id": 2, "dept": "eng", "amount": None, "rating": 4},
    {"id": 3, "dept": "eng", "amount": 200, "rating": None},
    {"id": 4, "dept": "sales", "amount": 50, "rating": 3},
    {"id": 5, "dept": "sales", "amount": 150, "rating": 5},
    {"id": 6, "dept": "hr", "amount": None, "rating": None},
]


def test_null_safe_comparisons_and_branch_immutability() -> None:
    base = Query(SAMPLE_ORDERS)
    high = base.filter(gt("amount", 80)).order_by("id")
    low = base.filter(lt("amount", 80)).order_by("id")

    # 原始 base 与两个派生分支互不污染，且 None 值参与 gt/lt 时返回 False 而非抛 TypeError
    assert [r["id"] for r in high.execute()] == [1, 3, 5]
    assert [r["id"] for r in low.execute()] == [4]
    assert len(base.execute()) == 6

    # 组合条件 not_ + eq 正常生效
    non_hr = base.filter(and_(not_(eq("dept", "hr")), ge("amount", 100))).order_by("id")
    assert [r["id"] for r in non_hr.execute()] == [1, 3, 5]


def test_group_by_aggregates_ignore_nulls_and_having_runs_after_aggregation() -> None:
    res = (
        Query(SAMPLE_ORDERS)
        .group_by(
            "dept",
            aggs=[
                AggSpec(alias="row_cnt", func="count", field="*"),
                AggSpec(alias="paid_cnt", func="count", field="amount"),
                AggSpec(alias="avg_amt", func="avg", field="amount"),
                AggSpec(alias="sum_amt", func="sum", field="amount"),
            ],
        )
        .having(gt("avg_amt", 100))
        .order_by("dept")
        .execute()
    )
    # eng: paid_cnt=2, sum=300, avg=150 (通过 having > 100)
    # sales: paid_cnt=2, sum=200, avg=100 (不大于 100)
    # hr: paid_cnt=0, avg=None (不大于 100)
    assert len(res) == 1
    assert res[0]["dept"] == "eng"
    assert res[0]["row_cnt"] == 3
    assert res[0]["paid_cnt"] == 2
    assert res[0]["avg_amt"] == 150.0
    assert res[0]["sum_amt"] == 300


def test_desc_sort_keeps_nulls_last_and_offset_applies_before_limit() -> None:
    # 按 amount 降序 + id 升序：非空从大到小，None 必须在末尾（NULLS LAST）
    ordered = (
        Query(SAMPLE_ORDERS)
        .order_by("amount", desc=True)
        .order_by("id", desc=False)
        .execute()
    )
    assert [r["id"] for r in ordered] == [3, 5, 1, 4, 2, 6]

    # offset(2).limit(2) 必须先跳过前 2 条 [3, 5] 再取 2 条 -> [1, 4]
    paged = (
        Query(SAMPLE_ORDERS)
        .order_by("amount", desc=True)
        .order_by("id", desc=False)
        .offset(2)
        .limit(2)
        .execute()
    )
    assert [r["id"] for r in paged] == [1, 4]
