"""Hidden holdout tests for task_06_invoice_ledger."""

from decimal import Decimal
import pytest
from src.ledger import InvoiceLedger
from src.money import convert_to_base, round_money
from src.tax import LineItem


def test_hidden_multi_currency_half_up_and_cumulative_refunds() -> None:
    assert round_money(Decimal("4.045")) == Decimal("4.05")
    assert convert_to_base(Decimal("19.99"), Decimal("1.125")) == Decimal("22.49")

    ledger = InvoiceLedger(current_rates={"GBP": Decimal("1.25")})
    items = [
        LineItem(sku="A", unit_price=Decimal("40.00"), quantity=2, discount_rate=Decimal("0.25"), tax_exempt=False),  # net 60
        LineItem(sku="B", unit_price=Decimal("20.00"), quantity=1, discount_rate=Decimal("0.10"), tax_exempt=True),   # net 18, tax 0
    ]
    inv = ledger.create_invoice("H-1", items, tax_rate=Decimal("0.15"), currency="GBP")
    # subtotal=78.00, tax=9.00, total=87.00 GBP -> 108.75 USD
    assert inv.total == Decimal("87.00")
    assert ledger.net_revenue_usd() == Decimal("108.75")

    ledger.current_rates["GBP"] = Decimal("1.40")
    assert ledger.refund("H-1", Decimal("50.00")) == Decimal("62.50")
    with pytest.raises(ValueError):
        ledger.refund("H-1", Decimal("37.01"))
    assert ledger.refund("H-1", Decimal("37.00")) == Decimal("46.25")
    assert ledger.net_revenue_usd() == Decimal("0.00")
