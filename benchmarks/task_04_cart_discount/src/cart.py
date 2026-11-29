"""Shopping cart domain model."""

from __future__ import annotations

from dataclasses import dataclass

from src.coupons import Coupon, apply_coupons


@dataclass(frozen=True)
class CartItem:
    sku: str
    unit_price: float
    quantity: int = 1


class ShoppingCart:
    """Customer shopping cart with coupon checkout."""

    def __init__(self, items: list[CartItem] = []) -> None:  # noqa: B006
        self._items = items

    def add_item(self, item: CartItem) -> None:
        if item.quantity <= 0 or item.unit_price < 0:
            raise ValueError("invalid item quantity or price")
        self._items.append(item)

    @property
    def items(self) -> list[CartItem]:
        return list(self._items)

    def subtotal(self) -> float:
        return round(sum(item.unit_price * item.quantity for item in self._items), 2)

    def checkout_total(self, coupons: list[Coupon] | None = None) -> float:
        return apply_coupons(self.subtotal(), coupons or [])
