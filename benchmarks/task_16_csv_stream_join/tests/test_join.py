"""CSV 引号解析与内/左连接端到端测试。"""

from src.csv_reader import parse_csv_line
from src.pipeline import join_csv_texts


def test_csv_line_preserves_commas_and_escaped_quotes_inside_quotes() -> None:
    line = 'u1,"Doe, Jane","Said ""Hello, World"""'
    assert parse_csv_line(line) == ["u1", "Doe, Jane", 'Said "Hello, World"']


def test_inner_and_left_join_handle_duplicates_null_keys_and_missing_right_cols() -> None:
    users_csv = (
        'uid,name\n'
        '1,"Alice, A"\n'
        '2,"Bob"\n'
        ',Anonymous\n'
    )
    orders_csv = (
        'oid,uid,item\n'
        'o1,1,Book\n'
        'o2,1,Pen\n'
        'o3,,GhostOrder\n'
    )

    inner = join_csv_texts(users_csv, orders_csv, left_on="uid", right_on="uid", how="inner")
    # uid=1 必须与 o1、o2 全量笛卡尔连接成 2 行；NULL 键不得与 NULL 键匹配！
    assert len(inner) == 2
    assert [(r["name"], r["oid"], r["item"]) for r in inner] == [
        ("Alice, A", "o1", "Book"),
        ("Alice, A", "o2", "Pen"),
    ]

    left = join_csv_texts(users_csv, orders_csv, left_on="uid", right_on="uid", how="left")
    assert len(left) == 4  # Alice×2 + Bob×1 + Anonymous×1
    bob_row = next(r for r in left if r["name"] == "Bob")
    assert bob_row["oid"] is None
    assert bob_row["item"] is None
    anon_row = next(r for r in left if r["name"] == "Anonymous")
    assert anon_row["oid"] is None
    assert anon_row["item"] is None
