"""标准 5 段 Cron（分 时 日 月 周）匹配与下次运行时间推算。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from src.calendar_utils import days_in_month
from src.fields import parse_field


@dataclass(frozen=True)
class CronSchedule:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 标准 Cron 星期：周日=0, 周一=1 .. 周六=6

    @classmethod
    def parse(cls, expression: str) -> CronSchedule:
        parts = expression.split()
        if len(parts) != 5:
            raise ValueError(f"Cron expression must have 5 fields, got {len(parts)}")
        return cls(
            minutes=frozenset(parse_field(parts[0], 0, 59)),
            hours=frozenset(parse_field(parts[1], 0, 23)),
            days=frozenset(parse_field(parts[2], 1, 31)),
            months=frozenset(parse_field(parts[3], 1, 12)),
            weekdays=frozenset(parse_field(parts[4], 0, 6, allow_sunday_seven=True)),
        )

    def matches(self, dt: datetime) -> bool:
        cron_weekday = dt.weekday()
        return (
            dt.minute in self.minutes
            and dt.hour in self.hours
            and dt.day in self.days
            and dt.month in self.months
            and cron_weekday in self.weekdays
        )

    def next_run(self, after: datetime, *, max_years: int = 8) -> datetime:
        """返回严格晚于 `after` 的下一次触发时间（秒与微秒清零）。"""
        cur = after.replace(second=0, microsecond=0)
        limit_year = after.year + max_years

        while cur.year <= limit_year:
            if cur.month not in self.months:
                next_month = cur.month + 1
                next_year = cur.year + (1 if next_month > 12 else 0)
                next_month = 1 if next_month > 12 else next_month
                cur = datetime(next_year, next_month, 1, 0, 0)
                continue

            max_day = days_in_month(cur.year, cur.month)
            if cur.day > max_day or cur.day not in self.days or (cur.weekday() not in self.weekdays):
                cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
                continue

            if cur.hour not in self.hours:
                cur = (cur + timedelta(hours=1)).replace(minute=0)
                continue

            if cur.minute not in self.minutes:
                cur = cur + timedelta(minutes=1)
                continue

            return cur

        raise RuntimeError("No matching run time found within search horizon")
