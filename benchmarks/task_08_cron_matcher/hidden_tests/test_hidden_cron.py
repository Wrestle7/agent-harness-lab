"""Hidden holdout tests for task_08_cron_matcher."""

from datetime import datetime
from src.calendar_utils import is_leap_year
from src.fields import parse_field
from src.scheduler import CronSchedule


def test_hidden_cron_month_step_and_saturday_rollover() -> None:
    assert parse_field("*/4", 1, 12) == {1, 5, 9}
    assert parse_field("2-10/3", 1, 31) == {2, 5, 8}
    assert is_leap_year(1900) is False
    assert is_leap_year(2400) is True

    # 2026-12-05 is Saturday (cron weekday 6); expression triggers on Monday (1) at 00:00
    mon_sched = CronSchedule.parse("0 0 * * 1")
    assert mon_sched.next_run(datetime(2026, 12, 5, 23, 59)) == datetime(2026, 12, 7, 0, 0)
    # 7 as Sunday
    sun7 = CronSchedule.parse("15 6 * * 7")
    assert sun7.matches(datetime(2026, 12, 6, 6, 15)) is True
