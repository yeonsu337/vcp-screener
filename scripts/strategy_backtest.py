"""전략별 백테스트. /strategies 화면이 읽는 web/public/data/strategy_backtest.json을 만든다.

    python scripts/strategy_backtest.py --data <market-data/data 폴더>

데이터: 종목은 github.com/jiaren19/market-data (Yahoo 일봉, SEC 실적, 지수 편입 이력),
ETF는 yfinance (분배금 반영).
규칙: 종가로 판단해 다음 날 시가에 매매한다. 편도 비용 0.15%. 그날의 S&P 500과
나스닥 100 구성 종목만 산다. 종목 전략에서 노는 현금의
이자, 세금, 환전 비용은 넣지 않는다. ETF 전략은 쉬는 돈을 초단기 국채(BIL)에 둔다.
데이 전략은 분봉이 필요해 여기서 계산할 수 없다. PC에서 계산한 일별 수익률
(scripts/day_returns.json)을 읽으며, 그 파일의 기간까지만 표시한다.
"""
from __future__ import annotations

import argparse
import json
import os
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import find_peaks

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web/public/data/strategy_backtest.json"
COST = 0.0015
START = pd.Timestamp("2016-02-01")
SECTORS = ["XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY"]
TREND_ASSETS = ["SPY", "EFA", "TLT", "GLD", "DBC"]          # 미국·선진국 주식, 장기 국채, 금, 원자재
MOMENTUM_ASSETS = ["SPY", "TLT", "GLD", "DBC", "UUP", "SH"]  # 달러와 S&P 500 인버스 포함
ETFS = sorted({*SECTORS, *TREND_ASSETS, *MOMENTUM_ASSETS, "BIL"})


# ---- 데이터와 신호
def load(path: str) -> pd.DataFrame | None:
    if not os.path.exists(path):
        return None
    d = pd.read_csv(path).dropna(subset=["open", "high", "low", "close", "adj_close"])
    k = d.adj_close / d.close
    out = pd.DataFrame({"o": d.open * k, "h": d.high * k, "l": d.low * k, "c": d.adj_close,
                        "v": d.volume.astype(float), "raw": d.close}).set_axis(pd.to_datetime(d.date))
    return out[~out.index.duplicated()]


def load_etfs(cal: pd.DatetimeIndex) -> tuple[pd.DataFrame, pd.DataFrame]:
    import yfinance as yf
    # 병렬로 받으면 yfinance 캐시가 잠겨 일부 종목이 빠질 때가 있다.
    d = yf.download(ETFS, start=cal[0], auto_adjust=True, progress=False, threads=False)
    opens, closes = (d[k].reindex(cal)[ETFS] for k in ("Open", "Close"))
    late = [t for t in ETFS if closes[t].iloc[-5:].isna().all()]
    if late:
        raise SystemExit(f"ETF 시세를 받지 못했습니다: {late}")
    return opens.ffill(), closes.ffill()


def is_vcp(h: np.ndarray, l: np.ndarray, close: float) -> bool:
    """screener.py detect_vcp의 패턴 조건 (90일, 수축이 갈수록 작아짐, 피벗 근처)."""
    hi, _ = find_peaks(h, distance=5, prominence=h.mean() * 0.03)
    lo, _ = find_peaks(-l, distance=5, prominence=l.mean() * 0.03)
    pairs, peak = [], None
    for x, kind in sorted([(x, 0) for x in hi] + [(x, 1) for x in lo]):
        if kind == 0:
            peak = h[x]
        elif peak is not None:
            if (peak - l[x]) / peak > 0.005:
                pairs.append((peak, l[x]))
            peak = None
    if len(hi) < 2 or len(pairs) < 2:
        return False
    pairs = pairs[-6:]
    depth = [(a - b) / a for a, b in pairs]
    pivot = max([a for a, _ in pairs] + ([peak] if peak is not None else []))
    return (all(b <= a for a, b in zip(depth, depth[1:])) and depth[0] >= 0.08 and depth[-1] < 0.12
            and max(depth) <= 0.35 and -12 < (close / pivot - 1) * 100 < 8)


def signals(args) -> tuple[str, dict] | None:
    sym, data_dir = args
    d = load(f"{data_dir}/{sym}.csv")
    if d is None or len(d) < 300:
        return None
    c, n = d.c, len(d)
    ma = {k: c.rolling(k).mean() for k in (5, 20, 50, 150, 200)}
    v50, v5 = d.v.rolling(50).mean(), d.v.rolling(5).mean()
    perf = lambda k: c / c.shift(k) - 1
    stage2 = (c > ma[50]) & (ma[50] > ma[150]) & (ma[150] > ma[200]) & (ma[200] / ma[200].shift(20) > 1.01)
    trend = (stage2 & (ma[20] > ma[50]) & (c >= c.rolling(252).max() * 0.9) & (perf(63) > 0) & (d.raw > 10)
             & (v50 > 5e5) & (c.pct_change().rolling(5).min() > -0.1))
    vcp = np.zeros(n, bool)
    for i in np.where(trend & (v5 / v50 < 0.7))[0]:
        if i >= 260:
            vcp[i] = is_vcp(d.h.values[i - 89:i + 1], d.l.values[i - 89:i + 1], c.values[i])
    move = c.diff()
    up, down = (x.ewm(alpha=0.5, adjust=False).mean() for x in (move.clip(lower=0), -move.clip(upper=0)))
    rsi2 = 100 - 100 / (1 + up / down.replace(0, np.nan))
    d = d.assign(m5=ma[5], m50=ma[50], m200=ma[200], v50=v50, trend=trend, vcp=vcp, rsi2=rsi2.fillna(100),
                 rs_raw=0.4 * perf(63) + 0.2 * perf(126) + 0.2 * perf(189) + 0.2 * perf(252))
    return sym, {k: d[k] for k in d.columns if k != "raw"}


class Market:
    """모든 배열은 [종목, 날짜]이고 날짜는 SPY 거래일이다."""

    def __init__(self, data_dir: str):
        member = pd.read_csv(f"{data_dir}/_membership.csv", dtype=str)
        spy = load(f"{data_dir}/SPY.csv")
        self.cal = spy.index
        with Pool() as pool:
            found = dict(x for x in pool.imap(signals, [(s, data_dir) for s in sorted(set(member.symbol))], 16) if x)
        self.syms = list(found)
        self.idx = {s: i for i, s in enumerate(self.syms)}
        grid = lambda key: np.array([found[s][key].reindex(self.cal).values.astype(float) for s in self.syms])
        for key in ("o", "h", "l", "c", "v", "m5", "m50", "m200", "v50", "rsi2"):
            setattr(self, key, grid(key))
        self.last = np.array([self.cal.searchsorted(found[s]["c"].index[-1]) for s in self.syms])
        self.close = pd.DataFrame(self.c).ffill(axis=1).values
        inside = np.zeros(self.c.shape, bool)
        for r in member.itertuples():
            if r.symbol in self.idx:
                a = pd.Timestamp(r.date_added) if isinstance(r.date_added, str) else self.cal[0]
                b = pd.Timestamp(r.date_removed) if isinstance(r.date_removed, str) else pd.Timestamp.max
                inside[self.idx[r.symbol]] |= (self.cal >= a) & (self.cal < b)
        self.member = inside
        raw = pd.DataFrame(np.where(inside, grid("rs_raw"), np.nan))
        self.rs = (raw.rank(pct=True) * 98 + 1).round().values
        self.trend = np.nan_to_num(grid("trend")).astype(bool) & inside & (self.rs >= 70)
        self.vcp = np.nan_to_num(grid("vcp")).astype(bool) & self.trend
        self.growth = self._growth(pd.read_csv(f"{data_dir}/_fundamentals.csv",
                                               parse_dates=["fiscal_quarter_end", "report_date"]))
        con = pd.read_csv(f"{data_dir}/_constituents.csv").set_index("symbol").sector
        self.sector = [con.get(s) for s in self.syms]
        self.spy = {k: spy[k].values for k in ("o", "c")}
        s = spy.c
        self.spy50, self.spy200 = s.rolling(50).mean().values, s.rolling(200).mean().values
        self.etf_o, self.etf_c = load_etfs(self.cal)

    def _growth(self, f: pd.DataFrame) -> np.ndarray:
        """발표 다음 날부터 130일 동안, 순이익 +25%와 매출 +15%를 넘긴 상태."""
        out = np.zeros(self.c.shape, bool)
        for sym, g in f.dropna(subset=["report_date"]).groupby("symbol"):
            if sym not in self.idx:
                continue
            g = g.sort_values("fiscal_quarter_end")
            for r in sorted(g.itertuples(), key=lambda r: r.report_date):
                year_ago = g[(g.fiscal_quarter_end - (r.fiscal_quarter_end - pd.Timedelta(days=365))).abs() < pd.Timedelta(days=20)]
                if not len(year_ago):
                    continue
                p = year_ago.iloc[0]
                ok = p.net_income > 0 and p.revenue > 0 and r.net_income >= 1.25 * p.net_income and r.revenue >= 1.15 * p.revenue
                a = self.cal.searchsorted(r.report_date, side="right")
                b = self.cal.searchsorted(r.report_date + pd.Timedelta(days=130))
                out[self.idx[sym], a:b] = ok      # 더 늦게 발표된 분기가 앞 분기를 덮는다
        return out


# ---- 종목 매매 계좌
def simulate(m: Market, entry: np.ndarray, rank: np.ndarray, exit_rule, slots: int, weight: float,
             stop: float | None = None, sector_cap: int | None = None) -> tuple[np.ndarray, list, list]:
    """entry[종목, 날짜]가 참이면 다음 날 시가 매수. stop은 장중 손절, exit_rule은 종가 판단."""
    a0, n = m.cal.searchsorted(START), len(m.cal)
    cash, pos, value, trades, sells, buys = 1.0, {}, [], [], [], []

    def close_out(s, i, price):
        nonlocal cash
        p = pos.pop(s)
        cash += p["q"] * price * (1 - COST)
        trades.append((m.syms[s], p["i"], i, price / p["e"] * (1 - COST) / (1 + COST) - 1))

    for i in range(a0, n):
        for s in sells:
            close_out(s, i, m.o[s, i] if m.o[s, i] > 0 else m.close[s, i])
        for s in buys:
            total = value[-1]
            amount = min(total * weight, cash)
            if amount < total * weight * 0.5 or not m.o[s, i] > 0:
                continue
            pos[s] = {"e": m.o[s, i], "q": amount / (m.o[s, i] * (1 + COST)), "i": i, "peak": m.o[s, i]}
            cash -= amount
        if stop:
            for s in [s for s, p in pos.items() if m.l[s, i] <= p["e"] * (1 - stop)]:
                level = pos[s]["e"] * (1 - stop)
                close_out(s, i, level if pos[s]["i"] == i else min(m.o[s, i], level))
        for s, p in pos.items():
            p["peak"] = max(p["peak"], m.close[s, i])
        value.append(cash + sum(p["q"] * m.close[s, i] for s, p in pos.items()))
        sells = [s for s, p in pos.items() if i >= m.last[s] or exit_rule(m, s, i, p)] if i < n - 1 else []
        held = [s for s in pos if s not in sells]
        buys = []
        for s in sorted(np.where(entry[:, i])[0], key=lambda s: -rank[s, i]):
            if len(held) >= slots:
                break
            if s in pos or (sector_cap and m.sector[s] and sum(m.sector[h] == m.sector[s] for h in held) >= sector_cap):
                continue
            buys.append(s)
            held.append(s)
    open_ = [(m.syms[s], p["i"], n - 1, m.close[s, -1] / p["e"] - 1) for s, p in pos.items()]
    return np.array(value), trades, open_


def exit_hold(m, s, i, p):
    r, held = m.close[s, i] / p["e"] - 1, i - p["i"]
    if r <= -0.30:
        return True
    if held == 63 and r - (m.spy["c"][i] / m.spy["o"][p["i"]] - 1) < -0.10:
        return True
    return held % 126 == 125 and not (m.c[s, i] > m.m200[s, i] and m.m50[s, i] > m.m200[s, i] and m.growth[s, i])


def exit_swing(m, s, i, p):
    c = m.close[s, i]
    return (p["peak"] >= 1.1 * p["e"] and c <= 0.85 * p["peak"]) or (c < m.m50[s, i] and m.v[s, i] >= 1.5 * m.v50[s, i - 1])


def exit_bounce(m, s, i, p):
    return m.c[s, i] > m.m5[s, i] or i - p["i"] >= 10


# ---- ETF 비중 전략
def etf_curve(m: Market, target: pd.DataFrame) -> np.ndarray:
    """target은 그날 종가에 정한 비중이고 다음 날 시가에 바꾼다. 남는 비중은 BIL이다."""
    t = target.reindex(columns=ETFS, fill_value=0.0)
    t["BIL"] = t["BIL"] + 1 - t.sum(axis=1)
    t, o, c = t.values, m.etf_o.values, m.etf_c.values
    v, w, out = 1.0, np.zeros(len(ETFS)), []
    for i in range(m.cal.searchsorted(START), len(m.cal)):
        if len(out):
            g = np.nan_to_num(o[i] / c[i - 1] - 1)
            v *= 1 + w @ g
            w = w * (1 + g) / (1 + w @ g)
        if not out or not np.array_equal(t[i - 1], t[i - 2]):   # 목표가 바뀐 날만 매매한다
            v *= 1 - np.abs(t[i - 1] - w).sum() * COST
            w = t[i - 1].copy()
        g = np.nan_to_num(c[i] / o[i] - 1)
        v *= 1 + w @ g
        w = w * (1 + g) / (1 + w @ g)
        out.append(v)
    return np.array(out)


def monthly(m: Market, pick, offset: int = 0) -> pd.DataFrame:
    """21거래일마다 pick(i)가 돌려주는 {ETF: 비중}으로 바꾼다. offset은 점검일을 미룬다."""
    t = np.zeros((len(m.cal), len(ETFS)))
    first, now = m.cal.searchsorted(START) - 1, {}
    for i in range(first, len(m.cal)):
        if i == first or (i - first) % 21 == offset:
            now = pick(i)
        for k, x in now.items():
            t[i, ETFS.index(k)] = x
    return pd.DataFrame(t, index=m.cal, columns=ETFS)


def top(m: Market, assets: list[str], n: int, days: int = 126):
    """days일 수익률 상위 n개를 같은 비중으로. 마이너스면 그 자리는 비운다."""
    def pick(i):
        r = (m.etf_c[assets].iloc[i] / m.etf_c[assets].iloc[i - days] - 1).nlargest(n)
        return {k: 1 / n for k, x in r.items() if x > 0}
    return pick


def above_line(m: Market, assets: list[str], days: int = 200):
    line = m.etf_c[assets].rolling(days).mean()
    return lambda i: {k: 1 / len(assets) for k in assets if m.etf_c[k].iloc[i] > line[k].iloc[i]}


def run_all(m: Market) -> dict[str, tuple[np.ndarray, list, list]]:
    c = m.spy["c"]
    up = (c > m.spy50) & (c > m.spy200)
    down = (c < m.spy50) & (c < m.spy200)
    fresh = m.trend & ~np.c_[np.zeros((len(m.syms), 1), bool), m.trend[:, :-1]]
    out = {
        "hold": simulate(m, fresh & m.growth, m.rs, exit_hold, 20, 0.05, sector_cap=5),
        "swing": simulate(m, m.vcp & m.growth & up, m.rs, exit_swing, 5, 0.125, stop=0.08),
        "bounce": simulate(m, m.member & (m.rsi2 < 10) & (m.c > m.m200), -m.rsi2, exit_bounce, 10, 0.10),
    }
    single = lambda etf, on: etf_curve(m, pd.DataFrame({etf: on.astype(float)}, index=m.cal))
    out["cash"] = (single("SPY", c > m.spy200), [], [])
    out["inverse"] = (single("SH", down), [], [])
    out["sector"] = (etf_curve(m, monthly(m, top(m, SECTORS, 3))), [], [])
    out["multi"] = (etf_curve(m, monthly(m, above_line(m, TREND_ASSETS))), [], [])
    out["momentum"] = (etf_curve(m, monthly(m, top(m, MOMENTUM_ASSETS, 2))), [], [])
    # 장투 절반, 인버스 전략 절반. 매일 비중을 맞춘다고 보고 재조정 비용은 넣지 않는다.
    r = lambda v: np.r_[v[0], v[1:] / v[:-1]] - 1
    out["hedged"] = (np.cumprod(1 + 0.5 * r(out["hold"][0]) + 0.5 * r(out["inverse"][0])), [], [])
    a0 = m.cal.searchsorted(START)
    out["spy"] = (c[a0:] / m.spy["o"][a0], [], [])
    return out


# ---- 평가
def declines(c: np.ndarray, limit: float) -> list[tuple[int, int]]:
    """고점 대비 limit 넘게 내린 구간의 (고점, 저점). 전고점을 회복해야 끝난다."""
    out, peak, low = [], 0, 0
    for i in range(len(c)):
        if c[i] >= c[peak]:
            if c[low] / c[peak] - 1 <= -limit:
                out.append((peak, low))
            peak = low = i
        elif c[i] < c[low]:
            low = i
    if c[low] / c[peak] - 1 <= -limit:
        out.append((peak, low))
    return out


def period(v: pd.Series, a, b) -> float | None:
    if a < v.index[0] or b > v.index[-1]:
        return None
    return round(float(v[b] / v[a] - 1) * 100, 2)


def evaluate(v: pd.Series, spy: pd.Series, windows: list, month_ago) -> dict:
    r = v.pct_change().dropna()
    by_month, bench = (x.resample("ME").last().pct_change().dropna() for x in (v, spy[v.index[0]:v.index[-1]]))
    bad = by_month[bench < 0]
    half = v.index[len(v) // 2]
    cagr = lambda x: round(float((x.iloc[-1] / x.iloc[0]) ** (252 / (len(x) - 1)) - 1) * 100, 1)
    return {"cagr": cagr(v), "mdd": round((v / v.cummax() - 1).min() * 100, 1),
            "sharpe": round(r.mean() / r.std() * 252 ** 0.5, 2) if r.std() else 0,
            "half": [cagr(v[:half]), cagr(v[half:])],
            "down_month_avg": round(bad.mean() * 100, 2), "down_month_win": round((bad > 0).mean() * 100),
            "down_months": len(bad), "last_month": period(v, month_ago, spy.index[-1]),
            "windows": [period(v, a, b) for a, b in windows]}


def robustness(m: Market, dates, spy: pd.Series, windows: list, month_ago) -> dict:
    """점검일과 관찰 기간을 바꿔도 결과가 유지되는지 본다. 좋은 조합을 고르는 용도가 아니다."""
    rules = {"momentum": [top(m, MOMENTUM_ASSETS, 2, d) for d in (63, 126, 189)],
             "multi": [above_line(m, TREND_ASSETS, d) for d in (100, 150, 200)]}
    out = {}
    for key, picks in rules.items():
        runs = [evaluate(pd.Series(etf_curve(m, monthly(m, pick, k)), index=dates), spy, windows, month_ago)
                for pick in picks for k in range(0, 21, 3)]
        out[key] = {"n": len(runs)}
        for f in ("cagr", "mdd", "down_month_avg", "down_month_win"):
            x = sorted(r[f] for r in runs)
            out[key][f] = [x[0], round(float(np.median(x)), 2), x[-1]]
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--data", required=True)
    m = Market(p.parse_args().data)
    a0 = m.cal.searchsorted(START)
    dates = m.cal[a0:]
    result = run_all(m)
    curves = {k: pd.Series(v[0], index=dates) for k, v in result.items()}
    day_file = Path(__file__).with_name("day_returns.json")
    day = json.loads(day_file.read_text()) if day_file.exists() else {}
    for key, rows in day.items():
        s = pd.Series({pd.Timestamp(d): x for d, x in rows["returns"].items()}).sort_index()
        curves[key] = (1 + s.reindex(dates[(dates >= s.index[0]) & (dates <= s.index[-1])]).fillna(0)).cumprod()
    spy = curves["spy"]
    windows = [(dates[a], dates[b]) for a, b in declines(spy.values, 0.09)]
    month_ago = dates[dates.searchsorted(dates[-1] - pd.DateOffset(months=1), side="right") - 1]
    iso = lambda d: d.date().isoformat()
    trades = lambda L: [{"t": s, "in": iso(m.cal[a]), "out": iso(m.cal[b]), "r": round(r * 100, 1)} for s, a, b, r in L]
    out = {"as_of": iso(dates[-1]), "start": iso(dates[0]), "cost_pct": COST * 100, "month_ago": iso(month_ago),
           "windows": [{"from": iso(a), "to": iso(b), "spy": period(spy, a, b)} for a, b in windows], "strategies": {}}
    for key, v in curves.items():
        weekly = v.resample("W-FRI").last().dropna()
        entry = {**evaluate(v, spy, windows, month_ago), "from": iso(v.index[0]), "to": iso(v.index[-1]),
                 "curve": [[iso(min(d, v.index[-1])), round(x, 4)] for d, x in weekly.items()],
                 "recent": [[iso(d), round(x / v.iloc[-min(len(v), 64)], 4)] for d, x in v.iloc[-64:].items()]}
        if key in day:
            entry["n_trades"], entry["win"] = day[key]["trades"], day[key]["win"]
        elif result[key][1]:
            _, closed, open_ = result[key]
            entry.update(n_trades=len(closed), win=round(np.mean([t[3] > 0 for t in closed]) * 100),
                         trades=trades(closed[-15:][::-1]), open=trades(open_))
        out["strategies"][key] = entry
    for key, x in robustness(m, dates, spy, windows, month_ago).items():
        out["strategies"][key]["robust"] = x
        print(key, x)
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for k, x in out["strategies"].items():
        print(f"{k:8s} CAGR {x['cagr']:5.1f} MDD {x['mdd']:6.1f} Sh {x['sharpe']:5.2f} half {x['half']} | 하락월 {x['down_month_avg']:5.2f}% "
              f"승 {x['down_month_win']}%({x['down_months']}) | 1개월 {x['last_month']} | n {x.get('n_trades')} | {x['windows']}")
    print([(w["from"], w["to"], w["spy"]) for w in out["windows"]])


if __name__ == "__main__":
    main()
