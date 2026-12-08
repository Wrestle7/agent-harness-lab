"""账单明细与税额计算模块。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from src.money import round_money, to_decimal


@dataclass(frozen=True)
class LineItem:
    sku: str
    unit_price: Decimal
    quantity: int
    discount_rate: Decimal = Decimal("0")  # 例如 Decimal("0.10") 表示 9 折（减 10%）
    tax_exempt: bool = False

    def gross_amount(self) -> Decimal:
        return round_money(to_decimal(self.unit_price) * self.quantity)

    def net_amount(self) -> Decimal:
        gross = self.gross_amount()
        discount = round_money(gross * to_decimal(self.discount_rate))
        return round_money(gross - discount)


def calculate_line_tax(item: LineItem, tax_rate: Decimal) -> Decimal:
    """计算单条商品明细的税额。"""
    return round_money(item.gross_amount() * to_decimal(tax_rate))


def calculate_invoice_totals(
    items: list[LineItem],
    tax_rate: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    """返回 (折后未税小计, 总税额, 含税总额)。"""
    subtotal = Decimal("0.00")
    tax_total = Decimal("0.00")
    for item in items:
        subtotal += item.net_amount()
        tax_total += calculate_line_tax(item, tax_rate)
    subtotal = round_money(subtotal)
    tax_total = round_money(tax_total)
    return subtotal, tax_total, round_money(subtotal + tax_total)
