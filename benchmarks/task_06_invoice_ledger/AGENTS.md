# Invoice Ledger 项目规则

1. 所有金额计算必须全程使用 `decimal.Decimal`，禁止先用 `float` 做乘除再转 `Decimal`。
2. 金额保留 2 位小数时，统一使用 `ROUND_HALF_UP`（传统四舍五入），不要使用银行家舍入（`ROUND_HALF_EVEN`）。
3. 税费仅对**折后净额**中的**应税商品（`tax_exempt=False`）**征收；免税商品税额恒为 `0.00`。
4. 退款必须使用原账单创建时锁定的汇率，且单张账单累计退款不得超过其折后含税总额。
