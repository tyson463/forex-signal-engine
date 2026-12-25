import pytest

from execution_slippage import measure_fill_slippage


@pytest.mark.parametrize(
    "side,reference,fill,expected_adverse,expected_improvement",
    [
        ("BUY", 1.1000, 1.1002, 2.0, 0.0),
        ("BUY", 1.1000, 1.0998, 0.0, 2.0),
        ("SELL", 1.1000, 1.0998, 2.0, 0.0),
        ("SELL", 1.1000, 1.1002, 0.0, 2.0),
    ],
)
def test_slippage_uses_executable_side_and_separates_price_improvement(
    side, reference, fill, expected_adverse, expected_improvement,
):
    result = measure_fill_slippage(
        quote_evidence={
            "side": side,
            "reference_executable_price": reference,
            "pip_size": 0.0001,
        },
        actual_fill_price=fill,
    )
    assert result["status"] == "MEASURED"
    assert result["adverse_slippage_cost_pips"] == pytest.approx(expected_adverse)
    assert result["price_improvement_pips"] == pytest.approx(expected_improvement)


def test_slippage_rejects_missing_or_invalid_quote_evidence():
    with pytest.raises(ValueError):
        measure_fill_slippage(quote_evidence={}, actual_fill_price=1.1)
