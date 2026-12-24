"""Entry limits and the six-month review. Run: python -m pytest tests"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import run_daily as rd  # noqa: E402

CONFIG = {"avoid_industries": ["Biotechnology"], "max_active_per_sector": 2}
TODAY = "2026-12-24"


def prices(start, end, n=252):
    close = np.linspace(start, end, n)
    return pd.DataFrame(
        {"Close": close, "Volume": np.full(n, 1e6)},
        index=pd.bdate_range(end=TODAY, periods=n),
    )


def row(ticker, **kw):
    base = {
        "ticker": ticker, "detected": True, "market": "US", "current_price": 100.0,
        "score": 80, "rs_rating": 90, "stage": 2, "sector": "Technology",
        "industry": "Semiconductors", "rules": {},
    }
    return {**base, **kw}


def held(first, **kw):
    base = {
        "first_detected": first, "detection_price": 95.0, "market": "US",
        "last_seen": first, "rs_rating": 90, "stage": 2, "sector": "Energy",
        "industry": "Oil", "soft_gate_streak": 0,
    }
    return {**base, **kw}


@pytest.fixture
def run(tmp_path, monkeypatch):
    def _run(rows, history, ohlcv=None, fund=None, today=TODAY):
        path = tmp_path / "history.json"
        path.write_text(json.dumps(history), encoding="utf-8")
        monkeypatch.setattr(rd, "HISTORY_PATH", path)
        monkeypatch.setattr(
            rd, "fetch_ohlcv",
            lambda ts, period: {t: ohlcv[t] for t in ts if t in (ohlcv or {})},
        )
        monkeypatch.setattr(rd, "fetch_fundamentals_us", lambda ts, delay: fund or {})
        monkeypatch.setattr(rd, "_lookup_classification", lambda t: ("", ""))
        return rd._update_detection_history(rows, today, CONFIG)
    return _run


GROWING = {"X": {"earningsQuarterlyGrowth": 0.40, "revenueGrowth": 0.20}}
FADED = {"X": {"earningsQuarterlyGrowth": 0.40, "revenueGrowth": 0.05}}
UP = {"X": prices(80, 100)}


def test_absence_alone_no_longer_sells(run):
    h = run([], {"X": held("2026-09-01")}, UP)
    assert not h["X"].get("exited")


def test_review_keeps_growing_uptrend_and_waits_six_more_months(run):
    h = run([], {"X": held("2026-06-01")}, UP, GROWING)
    assert not h["X"].get("exited") and h["X"]["last_review"] == TODAY
    h = run([], h, UP, FADED, today="2027-01-20")
    assert not h["X"].get("exited")


def test_review_sells_when_growth_fades(run):
    h = run([], {"X": held("2026-06-01")}, UP, FADED)
    assert h["X"]["exited"] and h["X"]["exit_reasons"][0].startswith("EX8")


def test_review_sells_when_trend_breaks(run):
    h = run([], {"X": held("2026-06-01", detection_price=80.0)}, {"X": prices(100, 80)}, GROWING)
    assert "trend broken" in h["X"]["exit_reasons"][0]


@pytest.mark.parametrize("ohlcv,fund", [({}, GROWING), (UP, {})])
def test_missing_data_postpones_review(run, ohlcv, fund):
    h = run([], {"X": held("2026-06-01")}, ohlcv, fund)
    assert not h["X"].get("exited") and "last_review" not in h["X"]


def test_non_us_reviewed_on_trend_only(run):
    h = run([], {"X": held("2026-06-01", market="KR")}, UP)
    assert not h["X"].get("exited") and h["X"]["last_review"] == TODAY


def test_sold_for_growth_does_not_reenter_without_growth(run):
    rows = [row("X", sector="Energy", industry="Oil")]
    h = run(rows, {"X": held("2026-06-01", soft_gate_streak=50)}, UP, FADED)
    assert h["X"]["exited"]
    for _ in range(4):
        h = run(rows, h, UP, FADED)
    assert h["X"]["exited"]
    rows[0]["rules"] = {"E1_eps_growth": {"value": 40.0}, "E3_rev_growth": {"value": 20.0}}
    h = run(rows, h, UP, FADED)
    assert not h["X"]["exited"]


def test_biotech_is_not_entered(run):
    r = row("BIO", sector="Healthcare", industry="Biotechnology")
    h = run([r], {})
    assert "BIO" not in h and "Biotechnology" in r["entry_blocked_reason"]


def test_sector_cap_blocks_third_entry_but_not_other_sectors(run):
    rows = [row("A"), row("B"), row("C"), row("D", sector="Energy")]
    h = run(rows, {})
    assert set(h) == {"A", "B", "D"}
    assert rows[2]["entry_blocked_reason"].startswith("sector cap")


def test_unknown_sector_is_not_blocked(run):
    assert "K" in run([row("K", market="KR", sector="", industry="")], {})
