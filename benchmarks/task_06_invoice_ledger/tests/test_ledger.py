"""账单精度、折后计税与锁定汇率退款测试。"""

from decimal import Decimal
import pytest

from src.ledger import InvoiceLedger
from src.money import convert_to_base, round_money
from src.tax import LineItem, calculate_invoice_totals


def test_round_money_uses_half_up_and_avoids_float_drift() -> None:
    # 银行家舍入 ROUND_HALF_EVEN 会把 2.005 舍成 2.00，项目要求 ROUND_HALF_UP -> 2.01
    assert round_money(Decimal("2.005")) == Decimal("2.01")
    assert round_money(Decimal("2.025")) == Decimal("2.03")
    # float(1.005) * float(1.0) 或 float(19.99) * float(1.15) 易触发二进制误差
    assert convert_to_base(Decimal("1.005"), Decimal("1.0")) == Decimal("1.01")
    assert convert_to_base(Decimal("35.85"), Decimal("1.05")) == Decimal("37.64")
    assert convert_to_base(Decimal("10.05"), Decimal("1.005")) == Decimal("10.10")


def test_tax_uses_post_discount_net_and_respects_exempt() -> None:
    items = [
        LineItem(sku="BOOK", unit_price=Decimal("100.00"), quantity=1, discount_rate=Decimal("0.20"), tax_exempt=False),
        LineItem(sku="MED", unit_price=Decimal("50.00"), quantity=1, discount_rate=Decimal("0.00"), tax_exempt=True),
    ]
    subtotal, tax_total, total = calculate_invoice_totals(items, tax_rate=Decimal("0.10"))
    assert subtotal == Decimal("130.00")  # 80.00 + 50.00
    assert tax_total == Decimal("8.00")   # 仅对折后 80.00 征 10% 税；免税商品为 0
    assert total == Decimal("138.00")


def test_refund_enforces_cumulative_cap_and_locked_fx_rate() -> None:
    ledger = InvoiceLedger(current_rates={"EUR": Decimal("1.20")})
    items = [LineItem(sku="PRO", unit_price=Decimal("100.00"), quantity=1)]
    inv = ledger.create_invoice("INV-1", items, tax_rate=Decimal("0.00"), currency="EUR")
    assert inv.total == Decimal("100.00")
    assert ledger.net_revenue_usd() == Decimal("120.00")

    # 市场汇率波动为 1.50，但对 INV-1 的退款必须按开票锁定的 1.20 汇率冲正
    ledger.current_rates["EUR"] = Decimal("1.50")
    r1 = ledger.refund("INV-1", Decimal("60.00"))
    assert r1 == Decimal("72.00")
    assert ledger.net_revenue_usd() == Decimal("48.00")

    # 累计退款 60 + 50 = 110 > 100，必须拒绝超额退款
    with pytest.raises(ValueError):
        ledger.refund("INV-1", Decimal("50.00"))

    # 剩余 40.00 退完后净收入严格归零（不受汇率波动影响）
    r2 = ledger.refund("INV-1", Decimal("40.00"))
    assert r2 == Decimal("48.00")
    assert ledger.net_revenue_usd() == Decimal("0.00")
