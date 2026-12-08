"""Cron 解析、闰年日历、星期映射与严格递增推算测试。"""

from datetime import datetime
import pytest

from src.calendar_utils import days_in_month, is_leap_year
from src.fields import parse_field
from src.scheduler import CronSchedule


def test_step_and_range_step_parsing() -> None:
    # 1-based 字段（月、日）使用 */step 必须从 min_val=1 开始，而不是 0
    assert parse_field("*/3", 1, 12) == {1, 4, 7, 10}
    assert parse_field("10-30/10", 0, 59) == {10, 20, 30}
    assert parse_field("5-7", 0, 6, allow_sunday_seven=True) == {0, 5, 6}


def test_gregorian_leap_year_rules() -> None:
    assert is_leap_year(2024) is True
    assert is_leap_year(2000) is True
    assert is_leap_year(2100) is False
    assert days_in_month(2100, 2) == 28
    assert days_in_month(2028, 2) == 29


def test_cron_weekday_mapping_and_strictly_after() -> None:
    # 2026-12-06 是周日（Cron weekday=0），2026-12-07 是周一（Cron weekday=1）
    sunday_sched = CronSchedule.parse("0 9 * * 0")
    assert sunday_sched.matches(datetime(2026, 12, 6, 9, 0)) is True
    assert sunday_sched.matches(datetime(2026, 12, 7, 9, 0)) is False

    # 即使 after 正好命中，next_run 也必须返回严格晚于 after 的下一次
    nxt = sunday_sched.next_run(datetime(2026, 12, 6, 9, 0))
    assert nxt == datetime(2026, 12, 13, 9, 0)

    # 带秒数偏移也必须推进到下一分钟再匹配
    every_15 = CronSchedule.parse("*/15 * * * *")
    assert every_15.next_run(datetime(2026, 12, 6, 10, 15, 30)) == datetime(2026, 12, 6, 10, 30)


def test_leap_day_schedule_skips_century_non_leap_year() -> None:
    leap_sched = CronSchedule.parse("30 8 29 2 *")
    nxt = leap_sched.next_run(datetime(2096, 3, 1, 0, 0), max_years=10)
    # 2100 不是闰年，必须跳过 2100 直接命中 2104-02-29
    assert nxt == datetime(2104, 2, 29, 8, 30)
