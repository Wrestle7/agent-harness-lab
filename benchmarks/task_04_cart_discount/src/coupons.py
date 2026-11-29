"""Coupon models and discount calculation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Coupon:
    """Coupon supporting either percentage discount (e.g. 10 = 10% off) or fixed amount off."""

    code: str
    kind: Literal["percent", "fixed"]
    value: float


def apply_coupons(subtotal: float, coupons: list[Coupon]) -> float:
    """Apply coupons to subtotal following business rules:

    1. Apply all percentage coupons first (multiplicatively in order, e.g. 10% then 20%).
    2. Then subtract all fixed-amount coupons.
    3. Floor final amount at 0.0 and round to 2 decimal places.
    """
    amount = float(subtotal)
    for coupon in coupons:
        if coupon.kind == "fixed":
            amount -= coupon.value
    for coupon in coupons:
        if coupon.kind == "percent":
            amount *= 1.0 - (coupon.value / 100.0)
    return round(max(0.0, amount), 2)
