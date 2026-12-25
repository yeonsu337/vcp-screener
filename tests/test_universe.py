"""Stock lists. Run: python -m pytest tests"""
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import run_daily as rd  # noqa: E402
import screener as sc  # noqa: E402

NASDAQ = """Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N
QQQ|Invesco QQQ Trust, Series 1|G|N|N|100|Y|N
ZTEST|NASDAQ TEST STOCK|Q|Y|N|100|N|N
ABCDW|Abcd Corp - Warrant|S|N|N|100|N|N
BIDU|Baidu, Inc. - American Depositary Shares|Q|N|N|100|N|N
UNIT|Uniti Group Inc. - Common Stock|Q|N|N|100|N|N
File Creation Time: 1225202604:01|||||||
"""
OTHER = """ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
BRK.B|Berkshire Hathaway Inc. New Common Stock|N|BRK.B|N|100|N|BRK=B
BAC$K|Bank of America Corporation 6.45% Preferred|N|BACpK|N|100|N|BAC-K
MPLX|MPLX LP Common Units Representing Limited Partner Interests|N|MPLX|N|100|N|MPLX
XYZ|Xyz Common Stock|A|XYZ|N|100|N|XYZ
File Creation Time: 1225202604:01|||||||
"""


def test_us_directory_keeps_only_common_stock():
    assert sc._parse_symbol_directory(NASDAQ, "NASDAQ") == {
        "AAPL": "Apple Inc.", "UNIT": "Uniti Group Inc.",
    }
    assert list(sc._parse_symbol_directory(OTHER, "NYSE")) == ["BRK-B", "MPLX"]


def _kr(volumes):
    return pd.DataFrame({
        "Code": ["005930", "247540", "0001A0"], "Name": ["삼성전자", "에코프로비엠", "x"],
        "Close": ["183400", "90000", "5000"], "Volume": volumes,
        "MarketId": ["STK", "KSQ", "STK"],
    })


def test_kr_listing_filter_and_blank_file():
    assert sc._filter_kr_listing(_kr(["6749071", "500000", "900000"]), ["KOSPI", "KOSDAQ"]) == {
        "005930.KS": "삼성전자", "247540.KQ": "에코프로비엠",
    }
    assert sc._filter_kr_listing(_kr([None, None, None]), ["KOSPI", "KOSDAQ"]) == {}


def test_lists_from_an_older_universe_are_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(rd, "UPTRENDS_PATH", tmp_path / "lists.json")
    (tmp_path / "lists.json").write_text('{"US": ["A"]}')
    assert rd._load_previous_uptrends() == {}


def test_one_market_failing_does_not_stop_the_scan(capsys):
    def boom():
        raise RuntimeError("down")
    assert sc._run_or_skip("US", boom) == []
    assert "::warning::US scan skipped: down" in capsys.readouterr().out


def test_us_scan_is_skipped_when_earnings_are_refused(tmp_path, monkeypatch, capsys):
    days = pd.bdate_range(end="2026-12-24", periods=300)
    close = pd.Series(range(100, 400), index=days, dtype=float)
    df = pd.DataFrame({"Close": close, "Volume": 1e6})
    (tmp_path / "u.json").write_text('{"A": "A Inc.", "B": "B Inc."}')
    monkeypatch.setattr(sc, "US_UNIVERSE_PATH", tmp_path / "u.json")
    monkeypatch.setattr(sc, "fetch_ohlcv", lambda ts, period: {t: df for t in ts})
    monkeypatch.setattr(sc, "fetch_benchmark", lambda m: None)
    monkeypatch.setattr(sc, "fetch_fundamentals_us", lambda ts, **k: {t: {"sector": None} for t in ts})
    assert sc._run_or_skip("US", sc._run_market_us, 0, False) == []
    assert "fundamentals for only 0 of 2" in capsys.readouterr().out
