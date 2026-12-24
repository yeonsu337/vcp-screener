"""Toss read-only client against a fake server built from the public spec."""
import sys
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import toss  # noqa: E402


class Res:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        return self._body


ITEM = {
    "symbol": "AAPL", "name": "Apple", "marketCountry": "US", "currency": "USD", "quantity": "1.5",
    "lastPrice": "65", "averagePurchasePrice": "100", "profitLoss": {"rate": "-0.35"},
}


@pytest.fixture
def server(monkeypatch, tmp_path):
    calls, queue = [], []

    def request(method, url, **kw):
        path = url.removeprefix(toss.BASE)
        calls.append((method, path, kw))
        if queue:
            return queue.pop(0)
        if path == "/oauth2/token":
            return Res(200, {"access_token": f"t{len(calls)}", "token_type": "Bearer", "expires_in": 3600})
        if path == "/api/v1/buying-power":
            return Res(200, {"result": {"currency": kw["params"]["currency"], "cashBuyingPower": "12.34"}})
        return Res(200, {"result": {"items": [ITEM]}})

    monkeypatch.setattr(toss.requests, "request", request)
    monkeypatch.setattr(toss.time, "sleep", lambda s: None)
    return toss.TossReader("id", "secret", tmp_path), calls, queue, tmp_path


def test_token_is_reused_across_runs(server):
    client, calls, _, home = server
    client.holdings(7)
    toss.TossReader("id", "secret", home).cash(7, "USD")
    assert [c[1] for c in calls] == ["/oauth2/token", "/api/v1/holdings", "/api/v1/buying-power"]
    assert calls[1][2]["headers"]["X-Tossinvest-Account"] == "7"


def test_revoked_token_is_renewed_once(server):
    client, calls, queue, _ = server
    client.holdings(7)
    queue.append(Res(401, {"error": {"code": "token-revoked", "message": ""}}))
    assert client.holdings(7) == [ITEM]
    assert [c[1] for c in calls][2:] == ["/api/v1/holdings", "/oauth2/token", "/api/v1/holdings"]


def test_rate_limit_waits_and_retries(server):
    client, _, queue, _ = server
    client.holdings(7)
    queue.append(Res(429, {}, {"Retry-After": "1"}))
    assert client.holdings(7) == [ITEM]


@pytest.mark.parametrize("body,code", [
    ({"error": "access_denied", "error_description": "x"}, "access_denied"),
    ({"error": {"code": "ip-not-allowed", "message": "x"}}, "ip-not-allowed"),
])
def test_blocked_ip_explains_the_fix(server, body, code):
    client, _, queue, _ = server
    queue.append(Res(403, body))
    with pytest.raises(toss.TossError, match="허용 IP 관리") as e:
        client.accounts()
    assert e.value.code == code


def test_order_paths_are_refused_before_any_request(server):
    client, calls, _, _ = server
    with pytest.raises(ValueError):
        client.get("/api/v1/orders", 7)
    assert calls == []


def test_report_compares_with_screener():
    history = {"AAPL": {"exited": False, "exit_date": "2026-01-01"}, "005930.KS": {"exited": True}}
    line = toss.report([ITEM], history, 30)[0]
    assert "-35.0%" in line and "보유 중" in line and "손절 기준(-30%) 도달" in line
    kr = {**ITEM, "symbol": "005930", "marketCountry": "KR", "profitLoss": {"rate": "0.1"}}
    line = toss.report([kr], history, 30)[0]
    assert "청산됨" in line and "손절" not in line


NEW = {"strategy": "growth_hold", "market": "US", "first_detected": "2026-12-24", "exited": False}


def test_only_new_rule_positions_are_sold():
    loser = {**ITEM, "symbol": "OLD"}
    sold = {**ITEM, "symbol": "OUT", "profitLoss": {"rate": "0.1"}}
    fine = {**sold, "symbol": "FINE"}
    history = {
        "AAPL": NEW,
        "OLD": {"exited": True, "exit_date": "2026-05-01", "exit_reasons": ["EX6"]},
        "OUT": {**NEW, "exited": True, "exit_date": "2026-12-24", "exit_reasons": ["EX9 lag"]},
        "FINE": NEW,
    }
    sells = toss.plan_sells([ITEM, loser, sold, fine], history, 30)
    assert [s["item"]["symbol"] for s in sells] == ["AAPL", "OUT"]
    assert "EX9 lag" in sells[1]["reason"]


def test_buy_signals_skip_held_old_and_expired():
    history = {
        "AAPL": NEW,
        "LOW": {**NEW, "rs_rating": 75},
        "BRK-B": {**NEW, "rs_rating": 95},
        "EDGE": {**NEW, "rs_rating": 71, "first_detected": "2026-12-20"},
        "LATE": {**NEW, "first_detected": "2026-12-19"},
        "OLD": {**NEW, "strategy": None},
        "OUT": {**NEW, "exited": True},
        "005930.KS": {**NEW, "market": "KR", "rs_rating": 80},
    }
    got = toss.buy_signals([ITEM], history, date(2026, 12, 24))
    assert [s["symbol"] for s in got] == ["BRK.B", "005930", "LOW", "EDGE"]


def test_buy_size_and_cash_shortage():
    def sig(symbol, market="US"):
        return {"symbol": symbol, "market": market, "entry": NEW}
    slot, cash = {"USD": D(500), "KRW": D(700000)}, {"USD": D(600), "KRW": D(0)}
    a, b, big, hk, none = toss.size_buys(
        [sig("A"), sig("B"), sig("BIG"), sig("1113.HK", "HK"), sig("NONE")],
        {"A": D(120), "B": D(100), "BIG": D(501)}, slot, cash)
    assert (a["quantity"], a["short"]) == (4, 0)
    assert (b["quantity"], b["short"]) == (5, 380)   # 600 - 480 leaves 120 for a 500 order
    assert big["quantity"] == 0 and "종목당 금액" in big["note"]
    assert "지원하지 않는" in hk["note"] and "시세" in none["note"]
