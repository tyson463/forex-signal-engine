"""Validation of broker-provided cTrader currency conversion chains."""
from __future__ import annotations


class ConversionChainError(ValueError):
    """Raised when cTrader's conversion chain cannot be safely followed."""


def validate_conversion_chain(symbols, *, first_asset_id: int, last_asset_id: int) -> list[dict]:
    """Validate the broker-ordered light-symbol chain connects both asset IDs."""
    for value in (first_asset_id, last_asset_id):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ConversionChainError("Conversion endpoint asset IDs must be positive integers.")
    if first_asset_id == last_asset_id:
        raise ConversionChainError("A conversion chain is unnecessary for identical assets.")
    if not symbols:
        raise ConversionChainError("cTrader returned an empty conversion chain.")

    current = first_asset_id
    result = []
    seen_ids = set()
    seen_assets = {first_asset_id}
    for symbol in symbols:
        try:
            symbol_id = int(symbol.symbolId)
            base_id = int(symbol.baseAssetId)
            quote_id = int(symbol.quoteAssetId)
            name = str(symbol.symbolName).strip()
        except (AttributeError, TypeError, ValueError) as exc:
            raise ConversionChainError("cTrader returned incomplete conversion symbol metadata.") from exc
        if symbol_id <= 0 or base_id <= 0 or quote_id <= 0 or base_id == quote_id or not name:
            raise ConversionChainError("cTrader returned invalid conversion symbol metadata.")
        if symbol_id in seen_ids:
            raise ConversionChainError("cTrader conversion chain contains a duplicate symbol.")
        seen_ids.add(symbol_id)
        if current == base_id:
            next_asset = quote_id
            direction = "BASE_TO_QUOTE"
        elif current == quote_id:
            next_asset = base_id
            direction = "QUOTE_TO_BASE"
        else:
            raise ConversionChainError("cTrader conversion symbols are not contiguous in broker order.")
        result.append({
            "symbol_id": symbol_id,
            "symbol_name": name,
            "base_asset_id": base_id,
            "quote_asset_id": quote_id,
            "direction": direction,
        })
        current = next_asset
        if current in seen_assets and current != last_asset_id:
            raise ConversionChainError("cTrader conversion chain contains an asset cycle.")
        seen_assets.add(current)
    if current != last_asset_id:
        raise ConversionChainError("cTrader conversion chain does not reach the requested deposit asset.")
    return result
