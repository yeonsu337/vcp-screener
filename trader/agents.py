"""테마별 에이전트. 무엇을 사고팔지만 제안하고, 수량과 허용 여부는 risk.py가 정한다.

hold  장투   추세 + 실적 성장. 스크리너(run_daily.py)의 growth_hold 신호를 그대로 따른다.
swing 스윙   VCP 감지 + 실적 성장 + 시장 상승 추세. VCP는 여기서만 매수 조건이다.
day   데이   시초 5분 고가 돌파(ORB), 당일 청산. VCP와 무관하다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from trader.feed import toss


@dataclass
class Idea:
    symbol: str
    reason: str
    stop: float | None = None    # 매수가 정해진 뒤 장중에 감시할 손절가
    stop_pct: float | None = None


def sma(bars: list[dict], n: int, key: str = "c") -> float | None:
    return sum(b[key] for b in bars[-n:]) / n if len(bars) >= n else None


def market_up(spy: list[dict]) -> bool:
    """SPY 종가가 50일선과 200일선 위."""
    m50, m200 = sma(spy, 50), sma(spy, 199)   # 토스 일봉은 한 번에 200개라 당일을 빼면 199개다
    return bool(m50 and m200 and spy[-1]["c"] > m50 and spy[-1]["c"] > m200)


def sold_since(sleeve: dict, symbol: str, day: str) -> bool:
    return any(t["symbol"] == symbol and t["exit_date"] >= day for t in sleeve["trades"])


# ---- 장투
def hold_entries(sleeve: dict, history: dict, today: date) -> list[Idea]:
    held = [{"marketCountry": "US", "symbol": s} for s in sleeve["positions"]]
    return [Idea(s["symbol"], f"추세 + 실적 성장 신호 {s['entry']['first_detected']}")
            for s in toss.buy_signals(held, history, today)
            if s["market"] == "US" and not sold_since(sleeve, s["symbol"], s["entry"]["first_detected"])]


def hold_exit(symbol: str, pos: dict, history: dict, bars: list[dict], stop_pct: float) -> str | None:
    entry = toss.find_entry({"marketCountry": "US", "symbol": symbol}, history)
    if entry and entry.get("exited") and entry["exit_date"] >= pos["date"]:
        return "스크리너 매도: " + "; ".join(entry["exit_reasons"])
    if bars and bars[-1]["t"].date().isoformat() >= pos["date"] and bars[-1]["c"] <= pos["entry"] * (1 - stop_pct / 100):
        return f"종가 기준 -{stop_pct}% 손절"
    return None


# ---- 스윙
def swing_entries(sleeve: dict, rows: list[dict], updated_day: str, spy: list[dict], cfg: dict) -> list[Idea]:
    if not market_up(spy):
        return []
    picks = [r for r in rows if r.get("market") == "US" and r.get("detected") and r.get("growth_pass")
             and not r.get("biotech_caution") and (r.get("rs_rating") or 0) >= 70 and r.get("pivot_price")]
    return [Idea(toss.toss_symbol(r["ticker"], "US"),
                 f"VCP 수축 {r['num_contractions']}회, 피벗 {r['pivot_price']}, RS {r['rs_rating']}",
                 stop_pct=cfg["stop_pct"])
            for r in sorted(picks, key=lambda r: -r["rs_rating"])
            if not sold_since(sleeve, toss.toss_symbol(r["ticker"], "US"), updated_day)]


def too_extended(price: float, rows: list[dict], symbol: str, cfg: dict) -> bool:
    pivot = next(r["pivot_price"] for r in rows if toss.toss_symbol(r["ticker"], "US") == symbol)
    return price > pivot * (1 + cfg["max_above_pivot_pct"] / 100)


def swing_exit(pos: dict, bars: list[dict]) -> str | None:
    """+10% 넘게 오른 뒤 고점 종가에서 -15%, 또는 거래량을 동반한 50일선 이탈."""
    since = [b["c"] for b in bars if b["t"].date().isoformat() >= pos["date"]]
    m50, v50 = sma(bars, 50), sma(bars[:-1], 50, "v")
    if not since or m50 is None or v50 is None:
        return None
    last, peak = bars[-1], max(since + [pos["entry"]])
    if peak >= pos["entry"] * 1.10 and last["c"] <= peak * 0.85:
        return f"고점 {peak:.2f}에서 -15%"
    if last["c"] < m50 and last["v"] >= 1.5 * v50:
        return "거래량을 동반한 50일선 이탈"
    return None


# ---- 데이
def opening_range(bars: list[dict], start: datetime, minutes: int) -> dict | None:
    """장 시작 후 minutes분의 시가, 고가, 저가, 종가, 거래량. 봉이 모자라면 None."""
    first = [b for b in bars if 0 < (b["t"] - start).total_seconds() <= minutes * 60]
    if len(first) < minutes:
        return None
    return {"o": first[0]["o"], "h": max(b["h"] for b in first), "l": min(b["l"] for b in first),
            "c": first[-1]["c"], "v": sum(b["v"] for b in first)}


def orb_setup(rng: dict | None, usual_volume: float | None, min_rvol: float) -> dict | None:
    """양봉으로 시작하고 거래량이 평소 이상이면 고가 돌파 매수, 저가 손절."""
    if not rng or not usual_volume or rng["c"] <= rng["o"] or rng["v"] < min_rvol * usual_volume:
        return None
    return {"level": rng["h"], "stop": rng["l"], "rvol": rng["v"] / usual_volume}
