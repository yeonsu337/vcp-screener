import copy
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from trader import agents, book as bk, day_backtest, main, risk  # noqa: E402
from trader.feed import ET, find_session, toss  # noqa: E402

DAY = date(2026, 12, 22)
START = datetime(2026, 12, 22, 9, 30, tzinfo=ET)
END = datetime(2026, 12, 22, 16, 0, tzinfo=ET)
CONFIG = json.loads((Path(main.__file__).parent / "config.json").read_text(encoding="utf-8"))


def bars(closes, last=date(2026, 12, 21), v=100.0):
    n = len(closes)
    return [{"t": datetime.combine(last - timedelta(days=n - 1 - i), datetime.min.time(), ET),
             "o": c, "h": c, "l": c, "c": c, "v": v} for i, c in enumerate(closes)]


def minute(m, o, h, l, c, v=100.0, start=START):
    return {"t": start + timedelta(minutes=m), "m": m, "o": o, "h": h, "l": l, "c": c, "v": v}


OPEN = [minute(1, 100, 101, 99, 100), *[minute(i, 100, 101, 99.5, 100.5) for i in range(2, 6)]]
VCP = {"ticker": "VVV", "market": "US", "detected": True, "growth_pass": True, "rs_rating": 90,
       "pivot_price": 50.0, "num_contractions": 3}


class FakeFeed:
    def __init__(self):
        self.px = {"SPY": 600.0, "VVV": 49.0, "HHH": 100.0, "NVDA": 100.0}
        self.rows, self.history, self.bars = [], {}, {}
        self.updated = "2026-12-22T02:00:00+00:00"

    def us_commission(self, day, fallback):
        return 0.001

    def prices(self, symbols):
        return {s: self.px[s] for s in symbols if s in self.px}

    def daily(self, symbol, before):
        return self.bars.get(symbol) or bars([500 + i for i in range(199)])

    def minutes(self, symbol, until, count=200):
        if symbol != "NVDA":
            return []
        start = until - timedelta(minutes=5)
        volume = 300.0 if start.date() == DAY else 100.0
        return [{**b, "t": start + timedelta(minutes=b["m"]), "v": volume} for b in OPEN]

    def screener(self):
        return {"updated_at": self.updated, "rows": self.rows, "history": self.history}


@pytest.fixture
def s(tmp_path, monkeypatch):
    monkeypatch.setattr(bk, "HOME", tmp_path)
    monkeypatch.setattr(bk, "PATH", tmp_path / "book.json")
    monkeypatch.setattr(main, "HALT", tmp_path / "HALT")
    cfg = copy.deepcopy(CONFIG)
    x = main.Session(FakeFeed(), cfg, bk.new_book(cfg), DAY, START, END, notify=lambda text: None)
    x.t = START + timedelta(minutes=10)
    return x


def test_no_order_path_and_live_mode_refused(monkeypatch, tmp_path):
    assert not any("order" in p for p in toss.READ_PATHS)
    (tmp_path / "config.json").write_text(json.dumps({**CONFIG, "mode": "live"}), encoding="utf-8")
    monkeypatch.setattr(main, "__file__", str(tmp_path / "main.py"))
    with pytest.raises(SystemExit):
        main.load_config()


def test_find_session_uses_early_close_and_skips_closed_market():
    cal = {"today": {"regularMarket": {"startTime": "2026-12-24T23:30:00.000+09:00", "endTime": "2026-12-25T03:00:00.000+09:00"}},
           "nextBusinessDay": {"regularMarket": None}}
    day, start, end = find_session(cal, datetime(2026, 12, 24, 9, 0, tzinfo=ET))
    assert (day, start.hour, start.minute, end.hour) == (date(2026, 12, 24), 9, 30, 13)
    assert find_session(cal, datetime(2026, 12, 24, 13, 0, tzinfo=ET)) is None


# ---- 스윙 (VCP)
def test_swing_buys_vcp_with_growth_and_sizes_by_risk(s):
    s.feed.rows = [VCP]
    s.daily(s.t)
    p = s.book["sleeves"]["swing"]["positions"]["VVV"]
    assert p["qty"] == int(10000 * 0.01 / 0.08 // 49)   # 손절 시 계좌의 1% 손실
    assert p["stop"] == pytest.approx(49 * 0.92)


@pytest.mark.parametrize("change", [{"detected": False}, {"growth_pass": False}, {"growth_pass": None},
                                    {"biotech_caution": True}, {"rs_rating": 60}, {"pivot_price": 45.0}])
def test_swing_skips_when_a_condition_fails(s, change):
    s.feed.rows = [{**VCP, **change}]
    s.daily(s.t)
    assert not s.book["sleeves"]["swing"]["positions"]


def test_swing_waits_in_a_weak_market(s):
    s.feed.rows, s.feed.bars["SPY"] = [VCP], bars([700 - i for i in range(199)])
    s.daily(s.t)
    assert not s.book["sleeves"]["swing"]["positions"]


def test_stale_screener_blocks_buys(s):
    s.feed.rows, s.feed.updated = [VCP], "2026-12-10T02:00:00+00:00"
    s.daily(s.t)
    assert not s.book["sleeves"]["swing"]["positions"]


def test_swing_exit_rules():
    pos = {"entry": 100.0, "date": "2026-12-01"}
    assert "고점" in agents.swing_exit(pos, bars([100] * 60 + [130, 110]))
    assert agents.swing_exit(pos, bars([100] * 60 + [130, 120])) is None
    falling = bars([100] * 60 + [95])
    assert agents.swing_exit(pos, falling) is None
    falling[-1]["v"] = 150
    assert "50일선" in agents.swing_exit(pos, falling)


# ---- 장투
SIGNAL = {"strategy": "growth_hold", "market": "US", "first_detected": "2026-12-21", "rs_rating": 80}


def test_hold_follows_screener_entry_and_exit(s):
    s.feed.history = {"HHH": dict(SIGNAL)}
    s.daily(s.t)
    assert s.book["sleeves"]["hold"]["positions"]["HHH"]["qty"] == 5
    s.daily(s.t)   # 하루 한 번만
    s.feed.history["HHH"].update(exited=True, exit_date="2026-12-22", exit_reasons=["EX9"])
    s.book["daily_done"] = None
    s.daily(s.t)
    hold = s.book["sleeves"]["hold"]
    assert not hold["positions"] and "EX9" in hold["trades"][0]["reason"]


def test_same_stock_is_not_held_by_two_strategies(s):
    s.feed.px["VVV"] = 49.0
    s.feed.history, s.feed.rows = {"VVV": dict(SIGNAL)}, [VCP]
    s.daily(s.t)
    assert "VVV" in s.book["sleeves"]["hold"]["positions"] and not s.book["sleeves"]["swing"]["positions"]


# ---- 데이
def test_day_breakout_stop_and_single_try(s):
    s.prepare_day()
    assert s.setups["NVDA"] == {"level": 101, "stop": 99, "rvol": 3.0}
    s.tick(s.t)
    day = s.book["sleeves"]["day"]
    assert not day["positions"]
    s.feed.px["NVDA"] = 101.1
    s.tick(s.t)
    assert day["positions"]["NVDA"]["qty"] == 23   # min(위험 0.5%, 비중 33%, 현금)
    s.feed.px["NVDA"] = 98.9
    s.tick(s.t)
    s.feed.px["NVDA"] = 101.1
    s.tick(s.t)
    assert not day["positions"] and len(day["trades"]) == 1
    assert day["cash"] == pytest.approx(10000 + 23 * (98.9 * 0.9995 * 0.999 - 101.1 * 1.0005 * 1.001))


def test_day_is_flat_before_close_and_gap_is_not_chased(s):
    s.prepare_day()
    s.feed.px["NVDA"] = 102.0
    s.tick(s.t)
    assert not s.book["sleeves"]["day"]["positions"]
    s.book["sleeves"]["day"]["day_done"].clear()
    s.feed.px["NVDA"] = 101.1
    s.tick(s.t)
    s.tick(END - timedelta(minutes=5))
    assert s.book["sleeves"]["day"]["trades"][0]["reason"] == "당일 청산"


def test_day_position_left_from_yesterday_is_sold(s):
    s.broker.buy("day", "NVDA", 1, 100.0, "2026-12-21", 90.0, "")
    s.tick(s.t)
    assert not s.book["sleeves"]["day"]["positions"]


def test_halt_blocks_buys_but_not_stops(s):
    main.HALT.touch()
    s.broker.buy("swing", "VVV", 10, 60.0, "2026-12-21", 55.0, "")
    s.prepare_day()
    s.feed.px["NVDA"] = 101.1
    s.tick(s.t)
    assert not any(x["positions"] for x in s.book["sleeves"].values())
    assert s.book["sleeves"]["swing"]["trades"]


def test_daily_loss_limit():
    cfg = CONFIG["sleeves"]["day"]
    b = bk.new_book(CONFIG)
    b["sleeves"]["day"].update(cash=9790.0, day_start_equity=10000.0)
    assert risk.size(b, "day", cfg, "X", 100.0, 99.0, {})[0] == 0


def test_book_survives_restart_and_corrupt_file_is_not_replaced(s):
    s.broker.buy("hold", "HHH", 1, 100.0, "2026-12-22", None, "")
    bk.save(s.book)
    assert bk.load(CONFIG) == s.book
    bk.PATH.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        bk.load(CONFIG)


# ---- 데이 백테스트
def test_backtest_fills():
    setup = {"level": 101, "stop": 99}
    f = lambda *b: day_backtest.trade_day(OPEN + list(b), setup, 5, 385)
    assert f(minute(6, 100, 100.9, 100, 100)) is None
    assert f(minute(6, 102, 103, 101.5, 102), minute(386, 104, 104, 104, 104)) == (102, 104, "마감")
    assert f(minute(6, 100, 102, 100, 101), minute(7, 98, 98, 97, 97)) == (101, 98, "손절")
    assert f(minute(6, 100, 102, 98, 101)) == (101, 99, "손절")


def test_status_needs_enough_trades_before_real_money(s):
    s.tick(s.t)
    assert "검증 중" in main.summary(s.book, CONFIG)
    sleeve = {"trades": [{}] * 100}
    gate = CONFIG["sleeves"]["day"]["gate"]
    assert "불가" in bk.verdict(sleeve, gate, 200, -0.01) and "가능" in bk.verdict(sleeve, gate, 200, 0.01)
