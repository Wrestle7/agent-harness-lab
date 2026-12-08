"""Hidden holdout tests for task_16_csv_stream_join."""

from src.csv_reader import parse_csv_line
from src.pipeline import join_csv_texts


def test_hidden_many_to_many_join_and_empty_quoted_fields() -> None:
    assert parse_csv_line('a,"","x,y,z","""quoted"""') == ["a", "", "x,y,z", '"quoted"']

    left_csv = "k,lv\n1,L1\n1,L2\n2,L3\n,LNULL\n"
    right_csv = "k,rv\n1,R1\n1,R2\n,RNULL\n"
    inner = join_csv_texts(left_csv, right_csv, left_on="k", right_on="k", how="inner")
    # 2x2 cartesian product for k=1 -> 4 rows; NULL never matches NULL
    assert len(inner) == 4
    assert sorted((r["lv"], r["rv"]) for r in inner) == [
        ("L1", "R1"),
        ("L1", "R2"),
        ("L2", "R1"),
        ("L2", "R2"),
    ]
    left = join_csv_texts(left_csv, right_csv, left_on="k", right_on="k", how="left")
    assert len(left) == 6
    l3 = next(r for r in left if r["lv"] == "L3")
    assert l3["rv"] is None
