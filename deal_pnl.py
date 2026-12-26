"""Aggregate realized cTrader DEMO deal PnL by position.

Only complete broker deal history can produce a net figure. The aggregation
includes entry/exit commissions, close gross PnL, swap and PnL conversion fees.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


def _has_field(message, name):
    try:
        return bool(message.HasField(name))
    except (AttributeError, ValueError):
        return getattr(message, name, None) is not None


def _amount(value, digits, label):
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 12:
        raise ValueError(f"invalid_{label}_money_digits")
    try:
        amount = Decimal(int(value)) / (Decimal(10) ** digits)
    except (TypeError, ValueError, InvalidOperation, OverflowError) as exc:
        raise ValueError(f"invalid_{label}_amount") from exc
    if not amount.is_finite():
        raise ValueError(f"non_finite_{label}_amount")
    return amount


def aggregate_position_deal_pnl(deals):
    """Aggregate a complete cTrader deal-history window by position ID.

    The history must include the position's opening and closing executions.
    Incomplete money metadata is surfaced as INCOMPLETE, never treated as zero.
    """
    positions = {}
    seen_deal_ids = set()
    for deal in deals or ():
        row = None
        try:
            status = int(getattr(deal, "dealStatus", 0) or 0)
            if status not in (2, 3):
                continue
            deal_id = int(getattr(deal, "dealId", 0) or 0)
            if deal_id <= 0 or deal_id in seen_deal_ids:
                raise ValueError("invalid_or_duplicate_deal_id")
            seen_deal_ids.add(deal_id)

            detail = deal.closePositionDetail if _has_field(deal, "closePositionDetail") else None
            position_id = int(
                (getattr(detail, "positionId", 0) if detail is not None else 0)
                or getattr(deal, "positionId", 0) or 0
            )
            if position_id <= 0:
                continue
            row = positions.setdefault(position_id, {
                "gross_profit": Decimal("0"),
                "swap": Decimal("0"),
                "commission": Decimal("0"),
                "pnl_conversion_fee": Decimal("0"),
                "deal_ids": [],
                "closed_volume": 0,
                "has_close_deal": False,
                "complete": True,
                "errors": [],
            })
            row["deal_ids"].append(deal_id)

            if not _has_field(deal, "commission"):
                raise ValueError("deal_commission_missing")
            if not _has_field(deal, "moneyDigits"):
                raise ValueError("deal_commission_precision_missing")
            row["commission"] += _amount(
                deal.commission, int(deal.moneyDigits), "deal_commission"
            )

            if detail is not None:
                row["has_close_deal"] = True
                if not _has_field(detail, "moneyDigits"):
                    raise ValueError("close_detail_precision_missing")
                for required_field in ("grossProfit", "swap", "pnlConversionFee"):
                    if not _has_field(detail, required_field):
                        raise ValueError(f"close_{required_field}_missing")
                digits = int(detail.moneyDigits)
                row["gross_profit"] += _amount(detail.grossProfit, digits, "gross_profit")
                row["swap"] += _amount(detail.swap, digits, "swap")
                row["pnl_conversion_fee"] += _amount(
                    detail.pnlConversionFee, digits, "pnl_conversion_fee"
                )
                if (_has_field(detail, "commission")
                        and not _has_field(deal, "commission")
                        and _amount(detail.commission, digits, "close_commission") != 0):
                    raise ValueError("close_commission_missing_from_deal")
                row["closed_volume"] += int(
                    getattr(detail, "closedVolume", 0)
                    or getattr(deal, "filledVolume", 0) or 0
                )
        except ValueError as exc:
            if row is not None:
                row["complete"] = False
                row["errors"].append(str(exc))
            else:
                raise

    result = {}
    for position_id, row in positions.items():
        complete = row["complete"] and row["has_close_deal"]
        net = (
            row["gross_profit"] + row["swap"]
            + row["commission"] - row["pnl_conversion_fee"]
            if complete else None
        )
        result[position_id] = {
            "status": "COMPLETE" if complete else "INCOMPLETE",
            "gross_profit": float(row["gross_profit"]),
            "swap": float(row["swap"]),
            "commission": float(row["commission"]),
            "pnl_conversion_fee": float(row["pnl_conversion_fee"]),
            "net_profit": float(net) if net is not None else None,
            "closed_volume": row["closed_volume"],
            "deal_ids": sorted(row["deal_ids"]),
            "errors": row["errors"],
        }
    return result
