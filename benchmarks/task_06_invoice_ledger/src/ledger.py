"""多币种账单与退款冲正台账。"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from src.money import convert_to_base, round_money, to_decimal
from src.tax import LineItem, calculate_invoice_totals


@dataclass
class InvoiceRecord:
    invoice_id: str
    currency: str
    fx_rate_to_usd: Decimal
    subtotal: Decimal
    tax_total: Decimal
    total: Decimal
    refunded_total: Decimal = Decimal("0.00")
    refunds: list[Decimal] = field(default_factory=list)


class InvoiceLedger:
    """管理账单开具、退款校验与美元基准汇总。"""

    def __init__(self, current_rates: dict[str, Decimal] | None = None) -> None:
        self.current_rates: dict[str, Decimal] = {"USD": Decimal("1.00")}
        if current_rates:
            self.current_rates.update({k: to_decimal(v) for k, v in current_rates.items()})
        self._invoices: dict[str, InvoiceRecord] = {}
        self._base_usd_entries: list[Decimal] = []

    def create_invoice(
        self,
        invoice_id: str,
        items: list[LineItem],
        *,
        tax_rate: Decimal,
        currency: str = "USD",
    ) -> InvoiceRecord:
        if invoice_id in self._invoices:
            raise ValueError(f"Duplicate invoice_id: {invoice_id}")
        if currency not in self.current_rates:
            raise ValueError(f"Unknown currency: {currency}")

        fx = self.current_rates[currency]
        subtotal, tax_total, total = calculate_invoice_totals(items, tax_rate)
        rec = InvoiceRecord(
            invoice_id=invoice_id,
            currency=currency,
            fx_rate_to_usd=fx,
            subtotal=subtotal,
            tax_total=tax_total,
            total=total,
        )
        self._invoices[invoice_id] = rec
        self._base_usd_entries.append(convert_to_base(total, fx))
        return rec

    def refund(self, invoice_id: str, amount: Decimal | int | str) -> Decimal:
        """对账单执行部分或全额退款，返回本次冲正的美元基准金额（正数）。"""
        if invoice_id not in self._invoices:
            raise KeyError(f"Unknown invoice_id: {invoice_id}")
        rec = self._invoices[invoice_id]
        refund_amt = round_money(amount)
        if refund_amt <= Decimal("0.00"):
            raise ValueError("Refund amount must be positive")

        if refund_amt > rec.total:
            raise ValueError("Refund exceeds invoice total")

        rec.refunded_total = round_money(rec.refunded_total + refund_amt)
        rec.refunds.append(refund_amt)

        usd_refund = convert_to_base(refund_amt, self.current_rates[rec.currency])
        self._base_usd_entries.append(-usd_refund)
        return usd_refund

    def net_revenue_usd(self) -> Decimal:
        total = sum(self._base_usd_entries, Decimal("0.00"))
        return round_money(total)
