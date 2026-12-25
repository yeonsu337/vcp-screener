"""Entry limits and sell rules. Run: python -m pytest tests"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import run_daily as rd  # noqa: E402

CONFIG = {
    **json.loads((ROOT / "config.json").read_text(encoding="utf-8")),
    "max_active_per_sector": 2, "stop_loss_pct": 30, "three_month_lag_pct": 10,
}
TODAY = "2026-12-24"
GROWING = {"earningsQuarterlyGrowth": 0.40, "revenueGrowth": 0.20}
FADED = {"earningsQuarterlyGrowth": 0.40, "revenueGrowth": 0.05}


def prices(start, end, n=252, today=TODAY):
    close = np.linspace(start, end, n)
    return pd.DataFrame(
        {"Close": close, "Volume": np.full(n, 1e6)},
        index=pd.bdate_range(end=today, periods=n),
    )


def row(ticker, **kw):
    base = {
        "ticker": ticker, "detected": False, "market": "US", "current_price": 100.0,
        "score": 80, "rs_rating": 90, "stage": 2, "sector": "Technology",
        "industry": "Semiconductors", "growth_pass": True,
    }
    return {**base, **kw}


def held(first, **kw):
    base = {
        "first_detected": first, "detection_price": 95.0, "market": "US",
        "last_seen": first, "sector": "Energy", "industry": "Oil",
        "strategy": rd.STRATEGY,
    }
    return {**base, **kw}


@pytest.fixture
def run(tmp_path, monkeypatch):
    def _run(rows, history, ohlcv=None, fund=None, today=TODAY, previous=(), index=None):
        path = tmp_path / "history.json"
        path.write_text(json.dumps(history), encoding="utf-8")
        monkeypatch.setattr(rd, "HISTORY_PATH", path)
        monkeypatch.setattr(
            rd, "fetch_ohlcv",
            lambda ts, period: {t: ohlcv[t] for t in ts if t in (ohlcv or {})},
        )
        monkeypatch.setattr(
            rd, "fetch_fundamentals_us", lambda ts, delay: {t: fund or {} for t in ts}
        )
        monkeypatch.setattr(rd, "fetch_benchmark", lambda m, period: index)
        monkeypatch.setattr(rd, "_lookup_classification", lambda t: ("", ""))
        prev = {} if previous is None else {m: list(previous) for m in ("US", "KR", "HK")}
        return rd._update_detection_history(rows, today, CONFIG, prev)
    return _run


FLAT_INDEX = prices(100, 100)["Close"]


# ---- entries
def test_enters_only_growing_stocks_that_newly_joined_the_uptrend(run):
    rows = [
        row("NEW"), row("OLD"), row("NOGROWTH", growth_pass=False),
        row("BASE", stage=1), row("VCP", detected=True, growth_pass=False),
    ]
    h = run(rows, {}, previous=["OLD"])
    assert set(h) == {"NEW"} and h["NEW"]["strategy"] == rd.STRATEGY


def test_no_entries_without_a_previous_scan(run):
    assert run([row("NEW")], {}, previous=None) == {}


def test_market_missing_from_a_scan_keeps_its_list(tmp_path, monkeypatch):
    monkeypatch.setattr(rd, "UPTRENDS_PATH", tmp_path / "lists.json")
    assert rd._load_previous_uptrends() == {}
    rd._save_uptrends([row("A"), row("K", market="KR")], {})
    rd._save_uptrends([row("B"), row("C", stage=1)], rd._load_previous_uptrends())
    assert rd._load_previous_uptrends() == {"US": ["B"], "KR": ["K"]}


def test_biotech_is_not_entered(run):
    r = row("BIO", sector="Healthcare", industry="Biotechnology")
    assert run([r], {}) == {} and "Biotechnology" in r["entry_blocked_reason"]


def test_sector_cap_keeps_the_strongest(run):
    rows = [row("A", rs_rating=71), row("B"), row("C"), row("D", sector="Energy")]
    assert set(run(rows, {})) == {"B", "C", "D"}
    assert rows[0]["entry_blocked_reason"].startswith("sector cap")


def test_position_cap(run):
    full = {f"H{i}": held("2026-12-01", sector=f"S{i}") for i in range(20)}
    r = row("NEW")
    assert "NEW" not in run([r], full) and "position cap" in r["entry_blocked_reason"]


@pytest.mark.parametrize("fund,entered", [(GROWING, True), (FADED, False), ({}, False)])
def test_non_us_growth_is_fetched(run, fund, entered):
    r = row("K", market="KR", sector="", industry="", growth_pass=False)
    assert ("K" in run([r], {}, fund=fund)) is entered


def test_buying_again_starts_a_new_record(run):
    old = held("2026-05-01", exited=True, exit_price=80.0)
    h = run([row("X")], {"X": old})
    assert h["X"]["detection_price"] == 100.0 and not h["X"].get("exited")
    assert h["X"]["past_trades"][0]["exit_price"] == 80.0


# ---- exits
def test_absence_and_old_short_term_stops_no_longer_sell(run):
    # -20% from entry, below the 50-day average, not in the scan
    h = run([], {"X": held("2026-12-01", detection_price=100.0)}, {"X": prices(110, 80)})
    assert not h["X"].get("exited")


def test_emergency_stop(run):
    h = run([], {"X": held("2026-12-01", detection_price=100.0)}, {"X": prices(110, 69)})
    assert h["X"]["exit_reasons"][0].startswith("EX2") and h["X"]["exit_price"] == 69.0


@pytest.mark.parametrize("last,sold", [(89, True), (95, False)])
def test_three_month_check_against_index(run, last, sold):
    pos = {"X": held("2026-09-20", detection_price=100.0)}
    h = run([], pos, {"X": prices(80, last)}, index=FLAT_INDEX)
    assert bool(h["X"].get("exited")) is sold


def test_three_month_check_runs_once_and_waits_for_index_data(run):
    pos = {"X": held("2026-09-20", detection_price=100.0)}
    h = run([], pos, {"X": prices(80, 89)}, index=None)
    assert "quarter_check" not in h["X"] and not h["X"].get("exited")
    h = run([], pos, {"X": prices(80, 95)}, index=FLAT_INDEX)
    h = run([], h, {"X": prices(80, 85)}, index=FLAT_INDEX)
    assert not h["X"].get("exited")


UP = {"X": prices(80, 100)}
OLD = {"quarter_check": "2026-09-01"}


def test_review_keeps_growing_uptrend_and_waits_six_more_months(run):
    h = run([], {"X": held("2026-06-01", **OLD)}, UP, GROWING)
    assert not h["X"].get("exited") and h["X"]["last_review"] == TODAY
    h = run([], h, UP, FADED, today="2027-01-20")
    assert not h["X"].get("exited")


def test_review_sells_when_growth_fades_or_trend_breaks(run):
    h = run([], {"X": held("2026-06-01", **OLD)}, UP, FADED)
    assert "growth faded" in h["X"]["exit_reasons"][0]
    h = run([], {"X": held("2026-06-01", detection_price=80.0, **OLD)}, {"X": prices(100, 80)}, GROWING)
    assert "trend broken" in h["X"]["exit_reasons"][0]


@pytest.mark.parametrize("ohlcv,fund", [({}, GROWING), (UP, {})])
def test_missing_data_postpones_review(run, ohlcv, fund):
    h = run([], {"X": held("2026-06-01", **OLD)}, ohlcv, fund)
    assert not h["X"].get("exited") and "last_review" not in h["X"]


def test_stale_price_never_triggers_a_sale(run):
    pos = held("2026-12-01", detection_price=100.0, current_price=50.0, return_pct=-50.0)
    assert not run([], {"X": pos}, {})["X"].get("exited")
