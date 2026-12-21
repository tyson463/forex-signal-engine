import pytest

from directional_intelligence import evaluate_directional_intelligence


def features(h4=(1.2, 1.1), h1=(1.2, 1.1), m15=(1.2, 1.1), rsi=60, structure="BULLISH", close=1.2, atr=0.01):
    def row(pair, value_rsi=55, direction="BULLISH", last=1.2):
        return {
            "ema50": pair[0], "ema200": pair[1], "rsi14": value_rsi,
            "last_close": last, "atr14": atr,
            "market_structure": {"direction": direction},
        }
    return {"H4": row(h4), "H1": row(h1), "M15": row(m15, rsi, structure, close)}


def test_directional_intelligence_prefers_confluence_without_changing_signal_count():
    result = evaluate_directional_intelligence(features(), current_signal="BUY")
    assert result["preferred_direction"] == "BUY"
    assert result["scores"]["BUY"] > result["scores"]["SELL"]
    assert result["signal_count_impact"] == 0
    assert result["execution_authorized"] is False


def test_directional_intelligence_detects_opposite_direction_evidence():
    rows = features(
        h4=(1.0, 1.1), h1=(1.0, 1.1), m15=(1.0, 1.1),
        rsi=40, structure="BEARISH", close=0.99,
    )
    result = evaluate_directional_intelligence(rows, current_signal="BUY")
    assert result["preferred_direction"] == "SELL"
    assert result["input_signal_agrees"] is False
    assert result["execution_authorized"] is False


def test_close_score_keeps_original_direction_as_research_default():
    rows = features(h4=(1.0, 1.0), h1=(1.0, 1.0), m15=(1.0, 1.0), rsi=50, structure="RANGE", close=1.0)
    result = evaluate_directional_intelligence(rows, current_signal="SELL")
    assert result["directional_edge"] == "CLOSE"
    assert result["preferred_direction"] == "SELL"


def test_invalid_features_fail_closed():
    rows = features()
    rows["M15"]["rsi14"] = 120
    with pytest.raises(ValueError, match="RSI"):
        evaluate_directional_intelligence(rows, current_signal="BUY")
