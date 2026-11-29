"""Tests for ShoppingCart and Coupon stacking."""

from __future__ import annotations

from src.cart import CartItem, ShoppingCart
from src.coupons import Coupon


def test_separate_carts_do_not_share_state() -> None:
    cart_a = ShoppingCart()
    cart_a.add_item(CartItem(sku="book", unit_price=50.0, quantity=2))

    cart_b = ShoppingCart()
    assert cart_b.items == []
    assert cart_b.subtotal() == 0.0


def test_percent_coupons_apply_before_fixed_coupons() -> None:
    cart = ShoppingCart()
    cart.add_item(CartItem(sku="headphones", unit_price=200.0, quantity=1))
    coupons = [
        Coupon(code="MINUS20", kind="fixed", value=20.0),
        Coupon(code="OFF10", kind="percent", value=10.0),
    ]
    # 200 * 0.9 = 180, then 180 - 20 = 160.0 (NOT (200 - 20) * 0.9 = 162.0)
    assert cart.checkout_total(coupons) == 160.0


def test_checkout_floors_at_zero() -> None:
    cart = ShoppingCart()
    cart.add_item(CartItem(sku="pen", unit_price=5.0, quantity=1))
    coupons = [Coupon(code="BIG50", kind="fixed", value=50.0)]
    assert cart.checkout_total(coupons) == 0.0
