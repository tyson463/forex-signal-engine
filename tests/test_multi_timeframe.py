import pytest

from multi_timeframe import score_multi_timeframe_setup


def features(fast, slow, rsi, structure):
    return {
        "ema50": fast,
        "ema200": slow,
        "rsi14": rsi,
        "market_structure": {"direction": structure},
    }


def aligned_buy():
    return {
        "H4": features(1.2, 1.1, 58, "BULLISH"),
        "H1": features(1.15, 1.1, 57, "BULLISH"),
        "M15": features(1.12, 1.1, 60, "BULLISH"),
    }


def test_fully_aligned_buy_scores_strong_but_only_for_risk_review():
    result = score_multi_timeframe_setup(aligned_buy())
    assert result["direction"] == "BUY"
    assert result["score"] == 100
    assert result["classification"] == "STRONG"
    assert result["ready_for_risk_review"] is True


def test_higher_timeframe_disagreement_rejects_setup():
    rows = aligned_buy()
    rows["H1"] = features(1.0, 1.1, 45, "BEARISH")
    result = score_multi_timeframe_setup(rows)
    assert result["direction"] == "WAIT"
    assert result["classification"] == "REJECT"
    assert result["ready_for_risk_review"] is False


def test_m15_confirmation_is_required_to_reach_candidate_score():
    rows = aligned_buy()
    rows["M15"] = features(1.0, 1.1, 75, "BEARISH")
    result = score_multi_timeframe_setup(rows)
    assert result["direction"] == "BUY"
    assert result["score"] == 50
    assert result["classification"] == "REJECT"
    assert result["ready_for_risk_review"] is False


def test_missing_timeframe_is_rejected():
    with pytest.raises(ValueError, match="Missing required timeframes"):
        score_multi_timeframe_setup({"H4": {}, "H1": {}})
