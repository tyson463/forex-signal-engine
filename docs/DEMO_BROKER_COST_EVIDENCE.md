# DEMO broker execution-cost evidence

The protected `GET /ctrader/deal-history` endpoint is read-only and requires the existing start-key header. It accepts a verified DEMO account ID and a UTC Unix-millisecond range no longer than seven days.

Each returned broker deal is upserted into `ctrader_broker_deal_audit`, keyed by `(account_id, deal_id)`. Raw protobuf JSON is retained alongside broker IDs, timestamps, execution price, volume, commission minor units and close-position gross/swap/conversion-fee minor units. Broker money precision is retained separately. Repeated imports update the same deal row instead of duplicating it.

## Evidence rules

- Missing broker fields remain SQL NULL. They are never rewritten as zero.
- The endpoint reports field coverage separately for all persisted deals and executed deals.
- Broker deal history can establish commission, realized gross result, swap and conversion-fee evidence when the broker supplies those fields.
- The order ledger's `result_json.execution_quote_evidence` records the pre-send executable BID/ASK, their broker timestamps, observed spread and the executable-side reference price.
- For a fully verified execution event, `result_json.fill_slippage` compares the broker deal's actual execution price with that reference. Adverse slippage and price improvement are reported separately.
- A reconciled position average is not substituted for a missing deal execution price.
- Entry/exit spread and slippage are not inferred from candle bars. Historical bid/ask ticks or contemporaneous executable quotes are required.
- The broker evidence endpoint deliberately returns `net_profit_certified=false`. Complete all-in net P&L still requires a matched position lifecycle, complete commission/swap/conversion-fee data, and verified spread and slippage on a consistent accounting basis.

## Safety

All collection uses the cTrader DEMO endpoint. The route never submits, modifies, closes or cancels orders. Live trading remains disabled. This evidence pipeline does not change strategy routing, trade frequency, risk limits or promotion decisions.
