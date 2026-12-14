from types import SimpleNamespace

from ctrader_accounts import _account_summary


def test_account_summary_requires_explicit_is_live_flag():
    account = SimpleNamespace(ctidTraderAccountId=12345, isLive=False)
    account.HasField = lambda name: name == "isLive"
    assert _account_summary(account) == {
        "ctidTraderAccountId": 12345,
        "isLive": False,
        "classification_confirmed": True,
    }


def test_account_summary_does_not_assume_missing_live_flag_means_demo():
    account = SimpleNamespace(ctidTraderAccountId=12345, isLive=False)
    account.HasField = lambda _name: False
    assert _account_summary(account) == {
        "ctidTraderAccountId": 12345,
        "isLive": None,
        "classification_confirmed": False,
    }
