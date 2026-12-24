"""데이 에이전트의 ORB 규칙을 토스 1분봉으로 검증한다.

    py -m trader.day_backtest --start 2025-12-01 --end 2026-12-23

받은 분봉은 ~/.toss/trader/minutes에 저장해 다시 쓴다. 본인 매매용 시세이므로 커밋하지 말 것.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as clock

from trader import agents
from trader.book import HOME
from trader.feed import ET, Feed
from trader.main import load_config

HALF_DAYS = {"2022-11-25", "2023-07-03", "2023-11-24", "2024-07-03", "2024-11-29", "2024-12-24",
             "2025-07-03", "2025-11-28", "2025-12-24", "2026-11-27", "2026-12-24"}


def at(day: date, h: int, m: int) -> datetime:
    return datetime.combine(day, clock(h, m), ET)


def load_day(feed, symbol: str, day: date) -> list[dict]:
    path = HOME / "minutes" / symbol / f"{day}.json"
    if path.exists():
        rows = json.loads(path.read_text())
    else:
        bars = {b["t"]: b for u in (at(day, 16, 0), at(day, 12, 40)) for b in feed.minutes(symbol, u)}
        rows = [[(b["t"] - at(day, 9, 30)).seconds // 60, b["o"], b["h"], b["l"], b["c"], b["v"]]
                for t, b in sorted(bars.items()) if at(day, 9, 30) < t <= at(day, 16, 0)]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows))
    return [dict(zip("mohlcv", r)) for r in rows]


def trade_day(bars: list[dict], setup: dict, n: int, flat: int) -> tuple[float, float, str] | None:
    """(진입가, 청산가, 사유). 한 봉에서 진입과 손절이 겹치면 손절로 본다."""
    entry = None
    for b in bars:
        if b["m"] <= n:
            continue
        if b["m"] > flat:
            return (entry, b["o"], "마감") if entry else None
        if entry is None:
            if b["h"] <= setup["level"]:
                continue
            entry = max(b["o"], setup["level"])
            if b["l"] <= setup["stop"]:
                return entry, setup["stop"], "손절"
        elif b["l"] <= setup["stop"]:
            return entry, min(b["o"], setup["stop"]), "손절"
    return (entry, bars[-1]["c"], "마감") if entry else None


def opening(bars: list[dict], n: int) -> dict | None:
    f = [b for b in bars if b["m"] <= n]
    if len(f) < n:
        return None
    return {"o": f[0]["o"], "h": max(b["h"] for b in f), "l": min(b["l"] for b in f), "c": f[-1]["c"],
            "v": sum(b["v"] for b in f)}


def backtest(data: dict[str, dict[str, list[dict]]], cfg: dict) -> list[dict]:
    n, flat, out = cfg["opening_minutes"], 390 - cfg["flat_minutes_before_close"], []
    for sym, days in data.items():
        seen: list[float] = []
        for day in sorted(days):
            rng = opening(days[day], n)
            if not rng:
                continue
            setup = agents.orb_setup(rng, sum(seen[-14:]) / 14 if len(seen) >= 14 else None, cfg["min_rvol"])
            seen.append(rng["v"])
            t = setup and trade_day(days[day], setup, n, flat)
            if t:
                out.append({"day": day, "symbol": sym, "gross": t[1] / t[0] - 1, "why": t[2],
                            "risk": 1 - setup["stop"] / t[0]})
    return out


def report(trades: list[dict], cost: float) -> str:
    def line(name, ts):
        g = [t["gross"] for t in ts]
        net = [x - 2 * cost for x in g]
        return (f"{name:<8} {len(ts):5d}건 | 승률 {sum(x > 0 for x in net) / len(ts):4.0%}"
                f" | 비용 전 {sum(g) / len(g):+.3%} | 비용 후 {sum(net) / len(net):+.3%}")
    groups = [("전체", trades)]
    groups += [(y, [t for t in trades if t["day"][:4] == y]) for y in sorted({t["day"][:4] for t in trades})]
    groups += [(s, [t for t in trades if t["symbol"] == s]) for s in dict.fromkeys(t["symbol"] for t in trades)]
    return "\n".join(line(*g) for g in groups if g[1])


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--start", type=date.fromisoformat, required=True)
    p.add_argument("--end", type=date.fromisoformat, required=True)
    a = p.parse_args()
    config = load_config()
    cfg, feed = config["sleeves"]["day"], Feed()
    days, before = set(), None
    while before is None or min(days) > a.start:
        extra = {"before": before} if before else {}
        res = feed.api.get("/api/v1/candles", symbol="SPY", interval="1d", count=200, **extra)
        days |= {datetime.fromisoformat(r["timestamp"]).astimezone(ET).date() for r in res["candles"]}
        before = res["nextBefore"]
        if not before:
            break
    days = sorted(d for d in days if a.start <= d <= a.end and d.isoformat() not in HALF_DAYS)
    jobs = [(s, d) for d in days for s in cfg["universe"]]
    data: dict = {s: {} for s in cfg["universe"]}
    with ThreadPoolExecutor(10) as pool:
        for i, ((s, d), bars) in enumerate(zip(jobs, pool.map(lambda j: load_day(feed, *j), jobs)), 1):
            data[s][d.isoformat()] = bars
            if i % 500 == 0:
                print(f"{i}/{len(jobs)}", flush=True)
    trades = backtest(data, cfg)
    (HOME / "day_trades.json").write_text(json.dumps(trades))
    fee = feed.us_commission(a.end, config["commission_fallback"])
    print(f"{days[0]} ~ {days[-1]}, 편도 비용 {fee + config['slippage']:.2%}")
    print(report(trades, fee + config["slippage"]))


if __name__ == "__main__":
    main()
