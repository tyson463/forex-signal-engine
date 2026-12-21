import pytest

from ctrader_auth import CTraderAuthError
from ctrader_session import (
    build_account_list_request,
    build_application_auth_request,
    build_demo_account_auth_request,
    build_symbols_list_request,
    build_symbols_by_id_request,
    build_subscribe_spots_request,
    build_unsubscribe_spots_request,
)


def test_application_auth_request_contains_runtime_credentials():
    request = build_application_auth_request("app-id", "app-secret")
    assert request.clientId == "app-id"
    assert request.clientSecret == "app-secret"


def test_account_list_request_contains_access_token():
    request = build_account_list_request("access-token")
    assert request.accessToken == "access-token"


def test_account_auth_request_is_built_only_for_explicit_demo_account():
    accounts = [
        {"ctidTraderAccountId": 12345, "isLive": False},
        {"ctidTraderAccountId": 67890, "isLive": True},
    ]
    request = build_demo_account_auth_request(accounts, 12345, "access-token")
    assert request.ctidTraderAccountId == 12345
    assert request.accessToken == "access-token"


def test_account_auth_request_rejects_live_or_unknown_account():
    with pytest.raises(CTraderAuthError):
        build_demo_account_auth_request(
            [{"ctidTraderAccountId": 12345, "isLive": True}],
            12345,
            "access-token",
        )
    with pytest.raises(CTraderAuthError):
        build_demo_account_auth_request(
            [{"ctidTraderAccountId": 12345}],
            12345,
            "access-token",
        )


def test_auth_request_builders_reject_missing_secrets():
    with pytest.raises(CTraderAuthError):
        build_application_auth_request("", "secret")
    with pytest.raises(CTraderAuthError):
        build_account_list_request("")
    with pytest.raises(CTraderAuthError):
        build_demo_account_auth_request(
            [{"ctidTraderAccountId": 12345, "isLive": False}],
            12345,
            "",
        )


def test_symbols_list_request_is_scoped_to_account_and_excludes_archived():
    request = build_symbols_list_request(49889986)
    assert request.ctidTraderAccountId == 49889986
    assert request.includeArchivedSymbols is False


def test_symbols_list_request_rejects_invalid_account_ids():
    for value in (0, -1, True, "49889986"):
        with pytest.raises(CTraderAuthError):
            build_symbols_list_request(value)


def test_symbol_metadata_and_spot_requests_are_scoped_to_demo_account():
    metadata = build_symbols_by_id_request(49889986, [1, 2, 4])
    assert metadata.ctidTraderAccountId == 49889986
    assert list(metadata.symbolId) == [1, 2, 4]

    subscribe = build_subscribe_spots_request(49889986, [1, 2, 4])
    assert subscribe.ctidTraderAccountId == 49889986
    assert list(subscribe.symbolId) == [1, 2, 4]
    assert subscribe.subscribeToSpotTimestamp is True

    unsubscribe = build_unsubscribe_spots_request(49889986, [1, 2, 4])
    assert unsubscribe.ctidTraderAccountId == 49889986
    assert list(unsubscribe.symbolId) == [1, 2, 4]


def test_spot_request_builders_reject_invalid_symbol_ids():
    for builder in (build_symbols_by_id_request, build_subscribe_spots_request, build_unsubscribe_spots_request):
        with pytest.raises(CTraderAuthError):
            builder(49889986, [])
        with pytest.raises(CTraderAuthError):
            builder(49889986, [0])


def test_spot_request_builders_reject_invalid_account_ids():
    for builder in (build_symbols_by_id_request, build_subscribe_spots_request, build_unsubscribe_spots_request):
        for account_id in (0, -1, True, "49889986"):
            with pytest.raises(CTraderAuthError):
                builder(account_id, [1, 2])



def test_daily_history_requests_are_bounded_and_account_scoped():
    from ctrader_session import build_daily_cashflow_request, build_daily_deals_request

    deals = build_daily_deals_request(49889986, 1000, 2000)
    assert deals.ctidTraderAccountId == 49889986
    assert deals.fromTimestamp == 1000
    assert deals.toTimestamp == 2000
    assert deals.maxRows == 1000

    cashflows = build_daily_cashflow_request(49889986, 1000, 2000)
    assert cashflows.ctidTraderAccountId == 49889986
    assert cashflows.fromTimestamp == 1000
    assert cashflows.toTimestamp == 2000


def test_daily_history_request_builders_reject_invalid_windows():
    from ctrader_session import build_daily_cashflow_request, build_daily_deals_request

    for builder in (build_daily_cashflow_request, build_daily_deals_request):
        with pytest.raises(CTraderAuthError):
            builder(49889986, 2000, 1000)
        with pytest.raises(CTraderAuthError):
            builder(49889986, 1000, 604801001)
        with pytest.raises(CTraderAuthError):
            builder(0, 1000, 2000)


def test_demo_market_order_request_has_relative_protection_and_idempotency_key():
    from ctrader_session import build_demo_market_order_request

    request = build_demo_market_order_request(
        account_id=49889986, symbol_id=1, side="BUY", volume=10000,
        entry_price="1.10000", stop_loss="1.09500",
        take_profit="1.11000", client_order_id="demo-test-order-001",
    )
    assert request.ctidTraderAccountId == 49889986
    assert request.symbolId == 1
    assert request.orderType == 1
    assert request.tradeSide == 1
    assert request.volume == 10000
    assert request.relativeStopLoss == 500
    assert request.relativeTakeProfit == 1000
    assert request.clientOrderId == "demo-test-order-001"


def test_demo_market_order_request_rejects_unprotected_or_invalid_orders():
    from ctrader_session import build_demo_market_order_request

    valid = dict(
        account_id=49889986, symbol_id=1, side="BUY", volume=10000,
        entry_price="1.10000", stop_loss="1.09500",
        take_profit="1.11000", client_order_id="demo-test-order-001",
    )
    for changes in (
        {"side": "LIVE"},
        {"volume": 0},
        {"client_order_id": ""},
        {"client_order_id": "x" * 51},
        {"stop_loss": "1.10100"},
        {"take_profit": "1.10500"},
        {"stop_loss": "1.095001"},
    ):
        with pytest.raises(CTraderAuthError):
            build_demo_market_order_request(**{**valid, **changes})


def test_demo_reconcile_close_and_order_details_requests_are_account_scoped():
    from ctrader_session import (
        build_demo_close_position_request,
        build_demo_reconcile_request,
        build_demo_order_details_request,
    )

    reconcile = build_demo_reconcile_request(49889986)
    assert reconcile.ctidTraderAccountId == 49889986

    close = build_demo_close_position_request(
        account_id=49889986, position_id=1234, volume=10000,
    )
    assert close.ctidTraderAccountId == 49889986
    assert close.positionId == 1234
    assert close.volume == 10000

    details = build_demo_order_details_request(account_id=49889986, order_id=5678)
    assert details.ctidTraderAccountId == 49889986
    assert details.orderId == 5678


def test_demo_close_and_reconcile_builders_reject_invalid_identifiers():
    from ctrader_session import build_demo_close_position_request, build_demo_reconcile_request

    for values in (
        {"account_id": 0, "position_id": 1, "volume": 100},
        {"account_id": 1, "position_id": 0, "volume": 100},
        {"account_id": 1, "position_id": 1, "volume": 0},
    ):
        with pytest.raises(CTraderAuthError):
            build_demo_close_position_request(**values)
    with pytest.raises(CTraderAuthError):
        build_demo_reconcile_request(True)


def test_demo_cancel_order_request_is_account_scoped():
    from ctrader_session import build_demo_cancel_order_request

    request = build_demo_cancel_order_request(account_id=49889986, order_id=12345)
    assert request.ctidTraderAccountId == 49889986
    assert request.orderId == 12345


def test_demo_cancel_order_request_rejects_invalid_identifiers():
    from ctrader_session import build_demo_cancel_order_request

    with pytest.raises(CTraderAuthError):
        build_demo_cancel_order_request(account_id=0, order_id=1)
    with pytest.raises(CTraderAuthError):
        build_demo_cancel_order_request(account_id=1, order_id=0)



def test_demo_amend_position_sltp_request_is_account_scoped():
    from ctrader_session import build_demo_amend_position_sltp_request

    request = build_demo_amend_position_sltp_request(
        account_id=49889986, position_id=1234,
        stop_loss="1.09500", take_profit="1.11000",
    )
    assert request.ctidTraderAccountId == 49889986
    assert request.positionId == 1234
    assert request.stopLoss == 1.095
    assert request.takeProfit == 1.11


def test_demo_amend_position_sltp_request_rejects_invalid_inputs():
    from ctrader_session import build_demo_amend_position_sltp_request

    for values in (
        dict(account_id=0, position_id=1234, stop_loss=1.09, take_profit=1.11),
        dict(account_id=49889986, position_id=0, stop_loss=1.09, take_profit=1.11),
        dict(account_id=49889986, position_id=1234, stop_loss=0, take_profit=1.11),
        dict(account_id=49889986, position_id=1234, stop_loss=1.09, take_profit=float("nan")),
    ):
        with pytest.raises(CTraderAuthError):
            build_demo_amend_position_sltp_request(**values)
