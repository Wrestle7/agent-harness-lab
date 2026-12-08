"""Hidden holdout tests for task_04_cart_discount."""

from src.cart import CartItem, ShoppingCart
from src.coupons import Coupon


def test_hidden_multi_cart_and_multi_coupon_stacking() -> None:
    c1 = ShoppingCart()
    c2 = ShoppingCart()
    c1.add_item(CartItem(sku="monitor", unit_price=500.0, quantity=2))  # 1000
    assert c2.subtotal() == 0.0

    coupons = [
        Coupon(code="F1", kind="fixed", value=50.0),
        Coupon(code="P1", kind="percent", value=20.0),
        Coupon(code="F2", kind="fixed", value=30.0),
        Coupon(code="P2", kind="percent", value=10.0),
    ]
    # Percent first: 1000 * 0.8 * 0.9 = 720, then fixed: 720 - 50 - 30 = 640.0
    assert c1.checkout_total(coupons) == 640.0
