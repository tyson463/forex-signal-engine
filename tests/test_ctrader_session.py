import pytest

from ctrader_auth import CTraderAuthError
from ctrader_session import (
    build_account_list_request,
    build_application_auth_request,
    build_demo_account_auth_request,
    build_symbols_list_request,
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
