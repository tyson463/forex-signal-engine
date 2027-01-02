import pytest
from research_spread_costs import collect_empirical_spread_costs


def _history_item():
    return {
        "symbol_id": 12, "digits": 5,
        "candles": [
            {"timestamp": 1_800_000_000, "low": 1.0500, "high": 1.0600},
            {"timestamp": 1_800_000_900, "low": 1.0550, "high": 1.0700},
        ],
    }


def test_spread_costs_use_verified_historical_p90_and_preserve_session_profile():
    calls = []
    def fetcher(**kwargs):
        calls.append(kwargs)
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "bid_count": 700, "ask_count": 710, "page_count": 3,
            "spread_distribution": {
                "overall": {"sample_count": 650, "p50": 0.8, "p90": 1.4, "p95": 1.8},
                "by_utc_hour": {"7": {"sample_count": 80, "p90": 1.0}, "8": {"sample_count": 5, "p90": 0.7}},
                "zero_spread_count": 120,
            },
        }
    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=fetcher,
    )
    assert result["spreads_pips"] == {"EURUSD": 1.4}
    assert result["spreads_pips_by_utc_hour"] == {"EURUSD": {7: 1.0}}
    assert result["reports"]["EURUSD"]["paired_quote_count"] == 650
    assert result["reports"]["EURUSD"]["price_out_of_range_tick_count"] == 0
    assert result["reports"]["EURUSD"]["zero_spread_quote_count"] == 120
    assert result["reports"]["EURUSD"]["by_utc_hour"]["7"]["p90"] == 1.0
    assert result["reports"]["EURUSD"]["sample_window_days"] == 0.01
    assert calls[0]["from_timestamp_ms"] == 1_800_000_000_000
    assert calls[0]["to_timestamp_ms"] == 1_800_000_900_000
    assert calls[0]["symbol_id"] == 12
    assert calls[0]["digits"] == 5
    assert calls[0]["reference_price_min"] == 1.05
    assert calls[0]["reference_price_max"] == 1.07
    assert calls[0]["max_pages_per_quote_window"] == 256
    assert calls[0]["max_total_pages"] == 4096
    assert calls[0]["window_size_ms"] == 24 * 60 * 60 * 1000


def test_spread_costs_reject_incomplete_or_under_sampled_history_without_fallback():
    def incomplete(**kwargs):
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": False,
            "spread_distribution": {"overall": {"sample_count": 900, "p90": 0.8}},
        }
    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=incomplete,
    )
    assert result["spreads_pips"] == {}
    assert result["errors"]["EURUSD"].startswith("historical_quote_response")


def test_spread_costs_require_minimum_paired_quotes():
    def under_sampled(**kwargs):
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "spread_distribution": {"overall": {"sample_count": 499, "p90": 0.8}},
        }
    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=under_sampled,
    )
    assert result["spreads_pips"] == {}
    assert result["errors"]["EURUSD"].startswith("insufficient_paired_historical_quotes_for_cost_estimate:499/500")



def test_spread_costs_distinguish_zero_p90_from_insufficient_quote_count():
    def zero_spread(**kwargs):
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "bid_count": 127899, "ask_count": 127913, "page_count": 60,
            "spread_distribution": {
                "overall": {"sample_count": 126739, "p50": 0.0, "p90": 0.0, "p95": 0.0},
            },
        }
    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=zero_spread,
    )
    assert result["spreads_pips"] == {}
    assert result["errors"]["EURUSD"].startswith("nonpositive_empirical_spread_cost_p90:0.0")
    assert "samples=126739" in result["errors"]["EURUSD"]


def test_spread_costs_accept_exact_integer_quote_counts_from_json_adapters():
    def string_counts(**kwargs):
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "bid_count": 127899, "ask_count": 127913, "page_count": 60,
            "spread_distribution": {
                "overall": {"sample_count": "126739", "p50": 0.0, "p90": 0.8, "p95": 1.0},
                "by_utc_hour": {"7": {"sample_count": "80", "p90": 0.7}},
            },
        }
    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=string_counts,
    )
    assert result["spreads_pips"] == {"EURUSD": 0.8}
    assert result["reports"]["EURUSD"]["paired_quote_count"] == 126739
    assert result["spreads_pips_by_utc_hour"] == {"EURUSD": {7: 0.7}}


def test_spread_costs_reject_fractional_or_boolean_quote_counts():
    for invalid in (126739.5, True, "126739.5", "unknown"):
        def invalid_count(**kwargs):
            return {
                "mode": "DEMO", "account_id": 123, "read_only": True,
                "orders_submitted": False, "complete": True,
                "spread_distribution": {"overall": {"sample_count": invalid, "p90": 0.8}},
            }
        result = collect_empirical_spread_costs(
            {"history": {"EURUSD": _history_item()}},
            client_id="id", client_secret="secret", access_token="token",
            account_id=123, pip_sizes={"EURUSD": 0.0001},
            fetch_history=invalid_count,
        )
        assert result["spreads_pips"] == {}
        assert "sample_count_type=" in result["errors"]["EURUSD"]


def test_spread_collection_invokes_symbol_checkpoint_before_broker_fetch():
    events = []

    def fetcher(**kwargs):
        events.append("fetch")
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "spread_distribution": {
                "overall": {"sample_count": 600, "p90": 0.9},
            },
        }

    collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=fetcher,
        symbol_checkpoint=lambda symbol: events.append("checkpoint:" + symbol),
    )
    assert events == ["checkpoint:EURUSD", "fetch"]


def test_spread_collection_restores_completed_symbol_without_broker_refetch():
    def forbidden_fetch(**kwargs):
        raise AssertionError("completed spread symbol must be restored from its durable checkpoint")

    saved_report = {
        "spread_cost_pips_by_utc_hour_p90": {"7": 0.7},
        "spread_cost_pips_p50": 0.6,
        "spread_cost_pips_p90": 0.9,
        "spread_cost_pips_p95": 1.1,
        "paired_quote_count": 600,
        "zero_spread_quote_count": 0,
        "bid_count": 610, "ask_count": 612, "page_count": 4,
        "by_utc_hour": {"7": {"sample_count": 80, "p90": 0.7}},
        "sample_window_days": 3, "quote_window_hours": 24,
        "history_exhaustion_verified": True,
        "pagination_method": "backward_until_empty_page",
        "source": "historical_demo_bid_ask_ticks",
        "cost_method": "per_symbol_empirical_p90_spread_proxy",
    }
    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=forbidden_fetch,
        resume_state={"EURUSD": {
            "complete": True, "cost": 0.9,
            "hourly": {"7": 0.7}, "report": saved_report,
        }},
    )
    assert result["spreads_pips"] == {"EURUSD": 0.9}
    assert result["spreads_pips_by_utc_hour"] == {"EURUSD": {"7": 0.7}}
    assert result["reports"]["EURUSD"] == saved_report


def test_legacy_partial_quote_checkpoint_restarts_only_spread_fetch_from_full_range():
    calls = []
    def fetcher(**kwargs):
        calls.append(kwargs)
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "spread_distribution": {"overall": {"sample_count": 600, "p90": 0.9}},
        }
    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=fetcher,
        resume_state={"EURUSD": {
            "complete": False,
            "quote_state": {"window_index": 2, "cursor": 1_799_999_000_000},
        }},
    )
    assert calls[0]["resume_state"] is None
    assert calls[0]["from_timestamp_ms"] == 1_800_000_000_000
    assert result["spreads_pips"] == {"EURUSD": 0.9}


def test_legacy_completed_spread_result_without_full_history_proof_is_refetched():
    calls = []
    def fetcher(**kwargs):
        calls.append(kwargs)
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "spread_distribution": {"overall": {"sample_count": 600, "p90": 0.9}},
        }
    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=fetcher,
        resume_state={"EURUSD": {
            "complete": True, "cost": 0.7, "hourly": {},
            "report": {"paired_quote_count": 600, "spread_cost_pips_p90": 0.7},
        }},
    )
    assert len(calls) == 1
    assert result["spreads_pips"] == {"EURUSD": 0.9}


def test_spread_collection_persists_each_completed_symbol_result():
    persisted = []
    def fetcher(**kwargs):
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "spread_distribution": {"overall": {"sample_count": 600, "p90": 0.9}},
        }
    collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=fetcher,
        symbol_result_checkpoint=lambda symbol, checkpoint: persisted.append((symbol, checkpoint)),
    )
    assert persisted[0][0] == "EURUSD"
    assert persisted[0][1]["complete"] is True
    assert persisted[0][1]["cost"] == 0.9



def test_spread_costs_pass_full_history_ranges_longer_than_31_days_to_quote_fetcher():
    calls = []

    def fetcher(**kwargs):
        calls.append(kwargs)
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "spread_distribution": {"overall": {"sample_count": 600, "p90": 0.9}},
        }

    start = 1_800_000_000
    end = start + 90 * 24 * 60 * 60
    history = {
        "history": {
            "EURUSD": {
                "symbol_id": 12, "digits": 5,
                "candles": [
                    {"timestamp": start, "low": 1.05, "high": 1.06},
                    {"timestamp": end, "low": 1.055, "high": 1.07},
                ],
            },
        },
    }
    result = collect_empirical_spread_costs(
        history,
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=fetcher,
    )

    assert result["spreads_pips"] == {"EURUSD": 0.9}
    assert calls[0]["from_timestamp_ms"] == start * 1000
    assert calls[0]["to_timestamp_ms"] == end * 1000
    assert result["reports"]["EURUSD"]["sample_window_days"] == 90



def test_spread_costs_propagate_ctrader_route_outage_for_durable_retry():
    import pytest
    from ctrader_auth import CTraderAuthError

    def unavailable(**kwargs):
        raise CTraderAuthError(
            "cTrader rejected historical tick request at application_auth (CANT_ROUTE_REQUEST)."
        )

    with pytest.raises(CTraderAuthError, match="CANT_ROUTE_REQUEST"):
        collect_empirical_spread_costs(
            {"history": {"EURUSD": _history_item()}},
            client_id="id", client_secret="secret", access_token="token",
            account_id=123, pip_sizes={"EURUSD": 0.0001},
            fetch_history=unavailable,
        )



def test_spread_collector_stops_after_first_broker_wide_timeout():
    calls = []

    def timed_out(**kwargs):
        calls.append(kwargs["symbol_id"])
        raise TimeoutError("cTrader DEMO historical-tick request timed out at tick_data")

    history = {"history": {
        "EURUSD": _history_item(),
        "GBPUSD": {**_history_item(), "symbol_id": 13},
    }}
    with pytest.raises(TimeoutError, match="timed out"):
        collect_empirical_spread_costs(
            history,
            client_id="id", client_secret="secret", access_token="token",
            account_id=123, pip_sizes={"EURUSD": 0.0001, "GBPUSD": 0.0001},
            fetch_history=timed_out,
        )
    assert calls == [12]


def test_spread_report_retains_raw_tick_price_guard_diagnostics():
    def fetcher(**kwargs):
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "complete": True,
            "spread_distribution": {
                "overall": {"sample_count": 600, "p50": 0.8, "p90": 1.1, "p95": 1.4},
                "by_utc_hour": {},
                "zero_spread_count": 0,
            },
            "tick_count_seen": 10000,
            "tick_count_accepted": 700,
            "tick_count_rejected_price_guard": 9300,
            "price_guard_rejected_min": 0.001,
            "price_guard_rejected_max": 0.002,
            "price_guard_rejected_samples": [0.001, 0.002],
            "price_guard_rejected_raw_samples": [
                {"raw_tick": 100, "decoded_price": 0.001},
            ],
        }

    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_history=fetcher,
    )
    report = result["reports"]["EURUSD"]
    assert report["tick_count_seen"] == 10000
    assert report["tick_count_accepted"] == 700
    assert report["tick_count_rejected_price_guard"] == 9300
    assert report["price_guard_rejected_raw_samples"][0]["raw_tick"] == 100



def test_production_spread_collector_uses_verified_dukascopy_paired_ticks():
    calls = []

    def dukascopy_fetcher(**kwargs):
        calls.append(kwargs)
        return {
            "mode": "HISTORICAL_EXTERNAL",
            "provider": "Dukascopy",
            "provider_version": "dukascopy-node@1.52.0",
            "source": "historical_dukascopy_bid_ask_ticks",
            "read_only": True,
            "orders_submitted": False,
            "complete": True,
            "provider_download_complete": True,
            "history_exhaustion_verified": True,
            "bid_count": 700,
            "ask_count": 700,
            "paired_quote_count": 700,
            "page_count": 1,
            "sample_window_days": 10,
            "requested_from_timestamp_ms": 1_799_000_000_000,
            "requested_to_timestamp_ms": 1_800_000_900_000,
            "source_file_sha256": "a" * 64,
            "source_provenance": "Dukascopy historical paired BID/ASK tick CSV",
            "tick_count_seen": 710,
            "tick_count_accepted": 700,
            "tick_count_rejected_price_guard": 10,
            "spread_distribution": {
                "overall": {"sample_count": 700, "p50": 0.8, "p90": 1.2, "p95": 1.5},
                "by_utc_hour": {"7": {"sample_count": 80, "p90": 1.0}},
                "zero_spread_count": 0,
                "data_quality": {"tick_rows_seen": 710, "paired_quote_count": 700},
            },
        }

    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_dukascopy_history=dukascopy_fetcher,
    )

    assert calls[0]["symbol"] == "EURUSD"
    assert calls[0]["minimum_paired_quotes"] == 500
    assert calls[0]["sample_window_days"] == 1
    assert result["spreads_pips"] == {"EURUSD": 1.2}
    assert result["source"] == "historical_dukascopy_bid_ask_ticks"
    report = result["reports"]["EURUSD"]
    assert report["paired_quote_count"] == 700
    assert report["provider_download_complete"] is True
    assert report["source_file_sha256"] == "a" * 64



def test_dukascopy_window_expands_only_when_first_window_has_fewer_than_500_quotes():
    from dukascopy_historical_quotes import DukascopyDataError

    calls = []

    def adaptive_fetcher(**kwargs):
        calls.append(kwargs["sample_window_days"])
        if kwargs["sample_window_days"] == 1:
            raise DukascopyDataError("dukascopy_insufficient_paired_tick_quotes:320/500")
        return {
            "mode": "HISTORICAL_EXTERNAL", "provider": "Dukascopy",
            "provider_version": "dukascopy-node@1.52.0",
            "source": "historical_dukascopy_bid_ask_ticks",
            "read_only": True, "orders_submitted": False, "complete": True,
            "provider_download_complete": True, "history_exhaustion_verified": True,
            "bid_count": 600, "ask_count": 600, "paired_quote_count": 600,
            "page_count": 1, "sample_window_days": 3,
            "source_file_sha256": "b" * 64,
            "spread_distribution": {
                "overall": {"sample_count": 600, "p50": 0.8, "p90": 1.2, "p95": 1.5},
                "by_utc_hour": {}, "zero_spread_count": 0,
            },
        }

    result = collect_empirical_spread_costs(
        {"history": {"EURUSD": _history_item()}},
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, pip_sizes={"EURUSD": 0.0001},
        fetch_dukascopy_history=adaptive_fetcher,
    )

    assert calls == [1, 3]
    assert result["spreads_pips"] == {"EURUSD": 1.2}
    assert result["reports"]["EURUSD"]["sample_window_days"] == 3
