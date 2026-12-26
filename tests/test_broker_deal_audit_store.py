from broker_deal_audit_store import (
    broker_deal_evidence_summary, persist_broker_deals,
)


class ProtoLike:
    def __init__(self, **fields):
        self.__dict__.update(fields)

    def HasField(self, name):
        return name in self.__dict__ and self.__dict__[name] is not None


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def executemany(self, sql, rows):
        self.conn.sql = sql
        self.conn.rows = list(rows)


class FakeConn:
    def cursor(self):
        return FakeCursor(self)

    def execute(self, sql, args):
        self.sql = sql
        self.args = args
        return self

    def fetchone(self):
        return (4, 3, 2, 1, 1, 3, 2)


def test_persists_raw_deal_evidence_idempotently_and_preserves_unknown_costs(monkeypatch):
    from google.protobuf import json_format
    monkeypatch.setattr(json_format, "MessageToDict", lambda deal, preserving_proto_field_name: {
        "dealId": deal.dealId, "commission": getattr(deal, "commission", None),
    })
    close_detail = ProtoLike(
        positionId=700, grossProfit=125, swap=-5, moneyDigits=2,
    )
    deal = ProtoLike(
        dealId=10, positionId=700, orderId=20, symbolId=1,
        executionTimestamp=1766620800000, dealStatus=2, tradeSide=1,
        volume=1000, filledVolume=1000, executionPrice=1.1,
        commission=-7, moneyDigits=2, closePositionDetail=close_detail,
    )
    conn = FakeConn()
    result = persist_broker_deals(conn, account_id=49889986, deals=[deal])
    assert result == {"received": 1, "unique_deal_ids": 1, "idempotent": True}
    assert "ON CONFLICT (account_id,deal_id) DO UPDATE" in conn.sql
    row = conn.rows[0]
    assert row[1] == 10
    assert row[13] == "-0.07"
    assert row[14] == 125
    assert row[15] == -5
    assert row[17] is None  # missing conversion fee stays unknown
    assert row[18] == 2


def test_persists_absent_commission_as_null_not_zero(monkeypatch):
    from google.protobuf import json_format
    monkeypatch.setattr(json_format, "MessageToDict", lambda deal, preserving_proto_field_name: {
        "dealId": deal.dealId,
    })
    deal = ProtoLike(dealId=11, dealStatus=2, executionTimestamp=1000)
    conn = FakeConn()
    persist_broker_deals(conn, account_id=1, deals=[deal])
    assert conn.rows[0][12] is None
    assert conn.rows[0][13] is None


def test_rejects_duplicate_or_missing_broker_deal_ids(monkeypatch):
    import pytest
    from google.protobuf import json_format
    monkeypatch.setattr(json_format, "MessageToDict", lambda deal, preserving_proto_field_name: {"dealId": getattr(deal, "dealId", None)})
    with pytest.raises(ValueError, match="unique"):
        persist_broker_deals(object(), account_id=1, deals=[
            ProtoLike(dealId=2), ProtoLike(dealId=2),
        ])
    with pytest.raises(ValueError, match="unique"):
        persist_broker_deals(object(), account_id=1, deals=[ProtoLike()])


def test_summary_reports_field_coverage_without_claiming_net_profit():
    conn = FakeConn()
    result = broker_deal_evidence_summary(
        conn, account_id=1, from_timestamp=100, to_timestamp=200,
    )
    assert result["persisted_deals"] == 4
    assert result["executed_deals"] == 3
    assert result["deals_with_commission_field"] == 2
    assert result["missing_commission_field"] == 1
    assert result["net_profit_certified"] is False
    assert "timestamped pre-trade" in result["slippage_evidence"]
