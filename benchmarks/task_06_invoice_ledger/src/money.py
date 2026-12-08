"""金额精度与多币种换算工具。"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_EVEN

CENT = Decimal("0.01")


def to_decimal(value: Decimal | int | str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def round_money(amount: Decimal | int | str) -> Decimal:
    """将金额精确舍入到分（2 位小数）。"""
    return to_decimal(amount).quantize(CENT, rounding=ROUND_HALF_EVEN)


def convert_to_base(amount: Decimal | int | str, fx_rate: Decimal | int | str) -> Decimal:
    """按汇率将原币种金额换算为基准币种并舍入到分。"""
    raw = float(amount) * float(fx_rate)
    return round_money(Decimal(str(raw)))
