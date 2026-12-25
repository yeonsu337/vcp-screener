"""
Daily screener runner (multi-market).
Reads config.json, runs the full pipeline, writes JSON for the Next.js frontend.

Outputs:
  web/public/data/results.json   — main table (all candidates, all markets)
  web/public/data/meta.json      — timestamp, counts, market breakdown
  web/public/data/charts/<T>.json — OHLCV for top N detected tickers
"""
from __future__ import annotations
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import warnings
warnings.filterwarnings("ignore")

from screener import (  # noqa: E402
    run_screener, fetch_ohlcv, fetch_benchmark, load_config,
    BENCHMARK_TICKERS,
    compute_composite_v2_from_row,
    fetch_fundamentals_us,
)
import pandas as pd  # noqa: E402

import numpy as np  # noqa: E402
import yfinance as yf  # noqa: E402

DATA_DIR = ROOT / "web" / "public" / "data"
CHARTS_DIR = DATA_DIR / "charts"
FIN_DIR = DATA_DIR / "financials"
SNAPSHOT_DIR = DATA_DIR / "score_snapshots"
HISTORY_PATH = DATA_DIR / "detection_history.json"
UPTRENDS_PATH = DATA_DIR / "uptrend_lists.json"
DATA_DIR.mkdir(parents=True, exist_ok=True)
CHARTS_DIR.mkdir(parents=True, exist_ok=True)
FIN_DIR.mkdir(parents=True, exist_ok=True)
SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

TOP_CHART_N = 50


# =============================================================================
# Financial data collection (IS/BS/CF + CANSLIM metrics)
# =============================================================================

def _safe(v) -> float | None:
    """Convert numpy/pandas value to JSON-safe float or None."""
    if v is None:
        return None
    try:
        f = float(v)
        return None if (np.isnan(f) or np.isinf(f)) else round(f, 2)
    except (ValueError, TypeError):
        return None


def _extract_row(df, row_name, periods: int = 5) -> list[float | None]:
    """Extract a row from yfinance financials DataFrame, up to `periods` columns."""
    if df is None or df.empty or row_name not in df.index:
        return [None] * periods
    vals = df.loc[row_name].values[:periods]
    return [_safe(v) for v in vals]


def _period_labels(df, periods: int = 5) -> list[str]:
    """Get date labels from yfinance financials DataFrame columns."""
    if df is None or df.empty:
        return [""] * periods
    return [c.strftime("%Y-%m-%d") if hasattr(c, "strftime") else str(c) for c in df.columns[:periods]]


def _ratio(num: float | None, den: float | None, pct: bool = False, ndigits: int = 2) -> float | None:
    """Safely divide num/den. Returns None on missing/zero. If pct=True, multiply by 100."""
    if num is None or den is None:
        return None
    try:
        if den == 0:
            return None
        r = num / den
        if pct:
            r *= 100
        return round(r, ndigits)
    except (ValueError, TypeError, ZeroDivisionError):
        return None


def _yoy_growth(vals: list[float | None], lag: int = 4) -> list[float | None]:
    """YoY growth: vals[i] vs vals[i+lag]. yfinance order is newest-first."""
    out: list[float | None] = []
    n = len(vals)
    for i in range(n):
        if i + lag < n and vals[i] is not None and vals[i + lag] is not None and vals[i + lag] != 0:
            try:
                out.append(round((vals[i] / vals[i + lag] - 1) * 100, 1))
            except (ValueError, TypeError, ZeroDivisionError):
                out.append(None)
        else:
            out.append(None)
    return out


def _compute_dividend_yield_series(t, periods: list[str], freq: str = "Q") -> list[float | None]:
    """
    For each period label (date string), compute dividend yield as:
       (sum of dividends paid in that period) / (avg close price in that period) * 100

    freq:
      "Q" — quarterly periods (3 months ending at period date)
      "A" — annual periods (12 months ending at period date)

    Returns list aligned with periods (same length, None where no data).
    """
    n = len(periods)
    out: list[float | None] = [None] * n
    if not periods or not any(periods):
        return out

    try:
        divs = t.dividends  # pandas Series indexed by datetime
        hist = t.history(period="6y", auto_adjust=False)
    except Exception:
        return out

    if hist is None or hist.empty:
        return out
    if divs is None or len(divs) == 0:
        return out

    # Strip timezone for comparison consistency
    try:
        if divs.index.tz is not None:
            divs.index = divs.index.tz_localize(None)
    except Exception:
        pass
    try:
        if hist.index.tz is not None:
            hist.index = hist.index.tz_localize(None)
    except Exception:
        pass

    months_back = 3 if freq == "Q" else 12
    for i, p in enumerate(periods):
        if not p:
            continue
        try:
            end = pd.Timestamp(p)
        except Exception:
            continue
        start = end - pd.DateOffset(months=months_back)
        try:
            div_sum = divs[(divs.index > start) & (divs.index <= end)].sum()
        except Exception:
            div_sum = 0
        try:
            mask = (hist.index > start) & (hist.index <= end)
            avg_close = hist.loc[mask, "Close"].mean()
        except Exception:
            avg_close = None
        if div_sum and avg_close and not pd.isna(avg_close) and avg_close != 0:
            try:
                # Annualize quarterly dividend (× 4) for comparability
                annual_div = float(div_sum) * (4 if freq == "Q" else 1)
                out[i] = round((annual_div / float(avg_close)) * 100, 2)
            except Exception:
                pass
        else:
            # If no dividend in the period but ticker has dividends elsewhere, leave None
            pass
    return out


def fetch_ticker_financials(ticker: str) -> dict | None:
    """
    Fetch IS/BS/CF + key metrics for a single ticker via yfinance.
    Returns a dict ready for JSON serialization, or None on failure.
    """
    try:
        t = yf.Ticker(ticker)
        info = t.info or {}
    except Exception as e:
        print(f"    [fin {ticker}] info failed: {e}")
        return None

    # Key metrics (Minervini / O'Neil focus)
    metrics = {
        "eps_ttm": _safe(info.get("trailingEps")),
        "eps_forward": _safe(info.get("forwardEps")),
        "pe_ttm": _safe(info.get("trailingPE")),
        "pe_forward": _safe(info.get("forwardPE")),
        "market_cap": _safe(info.get("marketCap")),
        "roe": _safe(info.get("returnOnEquity")),
        "roa": _safe(info.get("returnOnAssets")),
        "profit_margin": _safe(info.get("profitMargins")),
        "gross_margin": _safe(info.get("grossMargins")),
        "operating_margin": _safe(info.get("operatingMargins")),
        "revenue_growth": _safe(info.get("revenueGrowth")),
        "earnings_growth": _safe(info.get("earningsGrowth")),
        "dividend_yield": _safe(info.get("dividendYield")),
        "payout_ratio": _safe(info.get("payoutRatio")),
        "currency": info.get("currency", "USD"),
        "sector": info.get("sector", ""),
        "industry": info.get("industry", ""),
        "name": info.get("shortName") or info.get("longName", ""),
    }

    # --- Annual financials (IS / BS / CF) — 5 years ---
    try:
        ann_is = t.financials
        ann_bs = t.balance_sheet
        ann_cf = t.cashflow
    except Exception:
        ann_is = ann_bs = ann_cf = None

    a_periods = _period_labels(ann_is, 5)
    a_revenue = _extract_row(ann_is, "Total Revenue", 5)
    a_op_income = _extract_row(ann_is, "Operating Income", 5)
    a_net_income = _extract_row(ann_is, "Net Income", 5)
    a_total_assets = _extract_row(ann_bs, "Total Assets", 5)
    a_total_liab = _extract_row(ann_bs, "Total Liabilities Net Minority Interest", 5)
    a_equity = _extract_row(ann_bs, "Stockholders Equity", 5)
    a_cash = _extract_row(ann_bs, "Cash And Cash Equivalents", 5)
    a_total_debt = _extract_row(ann_bs, "Total Debt", 5)
    a_current_assets = _extract_row(ann_bs, "Current Assets", 5)
    a_current_liab = _extract_row(ann_bs, "Current Liabilities", 5)
    a_op_cf = _extract_row(ann_cf, "Operating Cash Flow", 5)
    a_capex = _extract_row(ann_cf, "Capital Expenditure", 5)
    a_free_cf = _extract_row(ann_cf, "Free Cash Flow", 5)

    # Derived: operating margin = op_income / revenue * 100
    a_op_margin = [_ratio(oi, rv, pct=True, ndigits=2) for oi, rv in zip(a_op_income, a_revenue)]
    # Derived: debt/equity, current ratio, cash ratio
    a_debt_to_equity = [_ratio(d, e) for d, e in zip(a_total_debt, a_equity)]
    a_current_ratio = [_ratio(ca, cl) for ca, cl in zip(a_current_assets, a_current_liab)]
    a_cash_ratio = [_ratio(c, cl) for c, cl in zip(a_cash, a_current_liab)]
    # Derived: ROE/ROA per period (pct)
    a_roe = [_ratio(ni, eq, pct=True, ndigits=2) for ni, eq in zip(a_net_income, a_equity)]
    a_roa = [_ratio(ni, ta, pct=True, ndigits=2) for ni, ta in zip(a_net_income, a_total_assets)]
    # Annual dividend yield series
    a_div_yield = _compute_dividend_yield_series(t, a_periods, freq="A")

    annual = {
        "periods": a_periods,
        "revenue": a_revenue,
        "gross_profit": _extract_row(ann_is, "Gross Profit", 5),
        "operating_income": a_op_income,
        "operating_margin": a_op_margin,
        "net_income": a_net_income,
        "eps": _extract_row(ann_is, "Diluted EPS", 5),
        "total_assets": a_total_assets,
        "total_liabilities": a_total_liab,
        "equity": a_equity,
        "cash": a_cash,
        "total_debt": a_total_debt,
        "current_assets": a_current_assets,
        "current_liabilities": a_current_liab,
        "debt_to_equity": a_debt_to_equity,
        "current_ratio": a_current_ratio,
        "cash_ratio": a_cash_ratio,
        "roe": a_roe,
        "roa": a_roa,
        "dividend_yield": a_div_yield,
        "operating_cf": a_op_cf,
        "capex": a_capex,
        "free_cf": a_free_cf,
    }

    # --- Quarterly financials — 12 quarters (3 years) ---
    try:
        q_is = t.quarterly_financials
        q_bs = t.quarterly_balance_sheet
        q_cf = t.quarterly_cashflow
    except Exception:
        q_is = q_bs = q_cf = None

    Q = 12
    q_periods = _period_labels(q_is, Q)
    q_revenue = _extract_row(q_is, "Total Revenue", Q)
    q_net_income = _extract_row(q_is, "Net Income", Q)
    q_eps = _extract_row(q_is, "Diluted EPS", Q)
    q_gross_profit = _extract_row(q_is, "Gross Profit", Q)
    q_op_income = _extract_row(q_is, "Operating Income", Q)

    # Quarterly BS
    q_total_debt = _extract_row(q_bs, "Total Debt", Q)
    q_equity = _extract_row(q_bs, "Stockholders Equity", Q)
    q_current_assets = _extract_row(q_bs, "Current Assets", Q)
    q_current_liab = _extract_row(q_bs, "Current Liabilities", Q)
    q_cash = _extract_row(q_bs, "Cash And Cash Equivalents", Q)
    q_total_assets = _extract_row(q_bs, "Total Assets", Q)

    # Quarterly CF
    q_op_cf = _extract_row(q_cf, "Operating Cash Flow", Q)
    q_capex = _extract_row(q_cf, "Capital Expenditure", Q)
    q_free_cf = _extract_row(q_cf, "Free Cash Flow", Q)

    # Derived ratios
    q_op_margin = [_ratio(oi, rv, pct=True, ndigits=2) for oi, rv in zip(q_op_income, q_revenue)]
    q_debt_to_equity = [_ratio(d, e) for d, e in zip(q_total_debt, q_equity)]
    q_current_ratio = [_ratio(ca, cl) for ca, cl in zip(q_current_assets, q_current_liab)]
    q_cash_ratio = [_ratio(c, cl) for c, cl in zip(q_cash, q_current_liab)]
    q_roe = [_ratio(ni, eq, pct=True, ndigits=2) for ni, eq in zip(q_net_income, q_equity)]
    q_roa = [_ratio(ni, ta, pct=True, ndigits=2) for ni, ta in zip(q_net_income, q_total_assets)]
    q_div_yield = _compute_dividend_yield_series(t, q_periods, freq="Q")

    quarterly = {
        "periods": q_periods,
        "revenue": q_revenue,
        "net_income": q_net_income,
        "eps": q_eps,
        "gross_profit": q_gross_profit,
        "operating_income": q_op_income,
        "operating_margin": q_op_margin,
        "total_debt": q_total_debt,
        "equity": q_equity,
        "current_assets": q_current_assets,
        "current_liabilities": q_current_liab,
        "cash": q_cash,
        "total_assets": q_total_assets,
        "debt_to_equity": q_debt_to_equity,
        "current_ratio": q_current_ratio,
        "cash_ratio": q_cash_ratio,
        "roe": q_roe,
        "roa": q_roa,
        "dividend_yield": q_div_yield,
        "operating_cf": q_op_cf,
        "capex": q_capex,
        "free_cf": q_free_cf,
        "eps_yoy": _yoy_growth(q_eps),
        "revenue_yoy": _yoy_growth(q_revenue),
        "operating_income_yoy": _yoy_growth(q_op_income),
    }

    # Annual YoY for IS items (lag=1)
    annual["revenue_yoy"] = _yoy_growth(a_revenue, lag=1)
    annual["operating_income_yoy"] = _yoy_growth(a_op_income, lag=1)
    annual["eps_yoy"] = _yoy_growth(annual["eps"], lag=1)
    annual["free_cf_yoy"] = _yoy_growth(a_free_cf, lag=1)

    return {
        "ticker": ticker,
        "metrics": metrics,
        "annual": annual,
        "quarterly": quarterly,
    }


def _lookup_classification(ticker: str) -> tuple[str, str]:
    """(sector, industry) from yfinance. HK/KR rows carry neither."""
    try:
        info = yf.Ticker(ticker).info or {}
        return info.get("sector") or "", info.get("industry") or ""
    except Exception as e:
        print(f"    [class {ticker}] lookup failed: {e}")
        return "", ""


def _is_avoided_industry(industry: str | None, config: dict) -> bool:
    return bool(industry) and industry in config.get("avoid_industries", [])


def _entry_block_reason(row: dict, history: dict, config: dict) -> str | None:
    """Why this ticker must not become a new position today, or None.

    An unknown sector or industry never blocks: HK/KR lookups can come back empty.
    """
    if _is_avoided_industry(row.get("industry"), config):
        return f"avoided industry: {row['industry']}"
    active = sum(1 for h in history.values() if not h.get("exited"))
    if active >= config["max_active"]:
        return f"position cap: {active} active (max {config['max_active']})"
    cap = config.get("max_active_per_sector")
    sector = row.get("sector")
    if cap and sector:
        held = sum(
            1 for h in history.values()
            if not h.get("exited") and h.get("sector") == sector
        )
        if held >= cap:
            return f"sector cap: {held} active in {sector} (max {cap})"
    return None


def _growth_yoy(row: dict) -> tuple[float | None, float | None]:
    """(earnings, revenue) growth in %, latest quarter vs a year earlier."""
    rules = row.get("rules") or {}
    eps = (rules.get("E1_eps_growth") or {}).get("value")
    rev = (rules.get("E3_rev_growth") or {}).get("value")
    return eps, rev


def _fetch_growth_yoy(ticker: str) -> tuple[float | None, float | None]:
    """Same as _growth_yoy for tickers without a scanned row (or HK/KR rows)."""
    fund = fetch_fundamentals_us([ticker], delay=0).get(ticker) or {}
    eps, rev = fund.get("earningsQuarterlyGrowth"), fund.get("revenueGrowth")
    return (
        None if eps is None else eps * 100,
        None if rev is None else rev * 100,
    )


def _growth_ok(eps: float | None, rev: float | None, config: dict) -> bool:
    return (
        eps is not None and rev is not None
        and eps >= config["min_eps_yoy_pct"] and rev >= config["min_rev_yoy_pct"]
    )


# Raise this when the way a universe is built changes. Lists made the old way
# are then ignored, so stocks that merely became visible are not bought as new;
# entries resume on the second run.
UNIVERSE_VERSION = 2


def _load_previous_uptrends() -> dict[str, list[str]]:
    """{market: Stage 2 tickers in that market's last non-empty scan}."""
    try:
        saved = json.loads(UPTRENDS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return saved["markets"] if saved.get("version") == UNIVERSE_VERSION else {}


def _save_uptrends(rows: list[dict], previous: dict[str, list[str]]) -> None:
    """Remember today's lists. A market whose scan came back empty keeps its
    older list; otherwise every stock in it would look new on the next good day."""
    current = dict(previous)
    for market in {r.get("market", "US") for r in rows}:
        current[market] = sorted(
            r["ticker"] for r in rows
            if r.get("market", "US") == market and r.get("stage") == 2
        )
    UPTRENDS_PATH.write_text(
        json.dumps({"version": UNIVERSE_VERSION, "markets": current}, indent=2),
        encoding="utf-8",
    )


def _update_detection_history(
    rows: list[dict], today: str, config: dict, previous_uptrends: dict[str, list[str]],
) -> dict:
    """
    Maintain the position log behind /backtest.

    Entry: a stock that newly joins the uptrend list (Stage 2, RS >= min_rs)
    and has earnings and revenue growth above the config minimums. Stocks
    already on the list are not chased: in the 11-year test, buying them any
    day returned less than buying only on the day they joined. VCP detection
    and the composite score do not affect entries.

    Every scanned row gets `growth_pass`; a blocked entry gets
    `entry_blocked_reason`. current_price is refreshed only while a position is
    open. A stock bought again after an exit starts a new record, and the old
    one moves to its `past_trades`.
    """
    history: dict = {}
    if HISTORY_PATH.exists():
        history = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))

    uptrend = {r["ticker"]: r for r in rows if r.get("stage") == 2}

    # Active entries saved before sectors were recorded still count to the cap.
    for ticker, h in history.items():
        if not h.get("exited") and "sector" not in h:
            h["sector"], h["industry"] = _lookup_classification(ticker)

    # Step 1: new entries, strongest RS first in case a cap is reached.
    # A market without an earlier list has nothing to compare with: no entries.
    joined = [
        r for t, r in uptrend.items()
        if t not in previous_uptrends.get(r.get("market", "US"), [t])
    ]
    for r in sorted(joined, key=lambda x: -(x.get("rs_rating") or 0)):
        ticker = r["ticker"]
        old = history.get(ticker)
        if old and not old.get("exited"):
            continue
        if r.get("market", "US") != "US":
            r["growth_pass"] = _growth_ok(*_fetch_growth_yoy(ticker), config)
        if not r.get("growth_pass"):
            continue
        if not r.get("sector"):
            r["sector"], r["industry"] = _lookup_classification(ticker)
            r["biotech_caution"] = _is_avoided_industry(r["industry"], config)
        blocked = _entry_block_reason(r, history, config)
        if blocked:
            r["entry_blocked_reason"] = blocked
            print(f"  {ticker} not entered: {blocked}")
            continue
        entry = {
            "first_detected": today,
            "detection_price": r.get("current_price"),
            "detection_score": r.get("score"),
            "market": r.get("market", "US"),
            "company": r.get("company", ""),
            "sector": r.get("sector", ""),
            "industry": r.get("industry", ""),
            "strategy": STRATEGY,
        }
        if old:
            past = old.pop("past_trades", [])
            entry["past_trades"] = past + [old]
        history[ticker] = entry

    # Step 1b: refresh screener fields for tracked stocks still on the list.
    for ticker, r in uptrend.items():
        if ticker in history:
            history[ticker]["last_seen"] = today
            history[ticker]["current_score"] = r.get("score")
            history[ticker]["rs_rating"] = r.get("rs_rating")
            history[ticker]["stage"] = r.get("stage")

    # Step 2: refresh prices for open positions. One year covers the 200-day MA.
    active_tickers = [t for t, h in history.items() if not h.get("exited")]
    active_ohlcv: dict[str, pd.DataFrame] = {}
    if active_tickers:
        print(f"\nRefreshing prices+OHLCV for {len(active_tickers)} active history tickers...")
        active_ohlcv = fetch_ohlcv(active_tickers, period="1y")
        updated = 0
        for t in active_tickers:
            df = active_ohlcv.get(t)
            if df is None or df.empty or "Close" not in df.columns:
                continue
            close = df["Close"].dropna()
            if len(close) > 0:
                history[t]["current_price"] = round(float(close.iloc[-1]), 2)
                updated += 1
        print(f"  {updated}/{len(active_tickers)} prices refreshed")

    # Step 2b: update peak return tracking + profit-taking signals (display only)
    _update_peak_metrics(history)

    # Step 3: check exit rules for open positions
    _check_exits(history, today, active_ohlcv, config)

    HISTORY_PATH.write_text(
        json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return history


STRATEGY = "growth_hold"           # tag on entries made under the current rules
QUARTER_CHECK_DAYS = 91            # EX9: one check against the index after ~3 months
REVIEW_INTERVAL_DAYS = 182         # EX8: re-check trend + growth every ~6 months held

# Display-only signals (do NOT trigger exit — let 10-baggers run)
PROFIT_SIGNAL_PCT_PARTIAL = 20.0   # +20% — "partial take signal"
PROFIT_SIGNAL_PCT_FULL = 25.0      # +25% — "full take signal"


def _update_peak_metrics(history: dict) -> None:
    """Track max return reached + profit-taking signals (display only, no exits)."""
    for h in history.values():
        if h.get("exited"):
            continue
        det_px = h.get("detection_price")
        cur_px = h.get("current_price")
        if not det_px or not cur_px:
            continue
        ret = (cur_px - det_px) / det_px * 100
        prev_peak = h.get("max_return_pct", -999.0)
        if ret > prev_peak:
            h["max_return_pct"] = round(ret, 2)
            h["peak_price"] = cur_px
        h["return_pct"] = round(ret, 2)
        # Profit-taking flags (display only)
        h["profit_signal_partial"] = h.get("max_return_pct", 0) >= PROFIT_SIGNAL_PCT_PARTIAL
        h["profit_signal_full"] = h.get("max_return_pct", 0) >= PROFIT_SIGNAL_PCT_FULL


def _review_position(
    ticker: str, h: dict, df: "pd.DataFrame | None", config: dict,
) -> tuple[bool | None, str]:
    """EX8 six-month review: (keep, detail).

    keep is None when prices or fundamentals are unavailable, so a failed
    download postpones the review instead of selling the position. HK/KR
    fundamentals are often missing for good, so those fall back to trend alone.
    """
    if df is None or df.empty or "Close" not in df.columns:
        return None, "no prices"
    close = df["Close"].dropna()
    if len(close) < 200:
        return None, "under 200 closes"
    last = float(close.iloc[-1])
    sma50 = float(close.iloc[-50:].mean())
    sma200 = float(close.iloc[-200:].mean())
    if not (last > sma200 and sma50 > sma200):
        return False, f"trend broken (close {last:.2f}, SMA50 {sma50:.2f}, SMA200 {sma200:.2f})"
    eps, rev = _fetch_growth_yoy(ticker)
    if eps is None or rev is None:
        if h.get("market", "US") != "US":
            return True, "trend intact, no fundamentals"
        return None, "no fundamentals"
    detail = f"earnings YoY {eps:.0f}%, revenue YoY {rev:.0f}%"
    if not _growth_ok(eps, rev, config):
        return False, f"growth faded ({detail})"
    return True, f"trend intact, {detail}"


def _lag_vs_index(h: dict, bench: "pd.Series | None") -> float | None:
    """Return since entry minus the local index's, in %p; None without data."""
    if bench is None or bench.empty or h.get("return_pct") is None:
        return None
    at_entry = bench[bench.index <= pd.Timestamp(h["first_detected"])]
    if at_entry.empty:
        return None
    index_ret = (float(bench.iloc[-1]) / float(at_entry.iloc[-1]) - 1) * 100
    return h["return_pct"] - index_ret


def _check_exits(
    history: dict,
    today: str,
    ohlcv_map: dict[str, "pd.DataFrame"],
    config: dict,
) -> None:
    """
    Close positions that hit a sell rule:
      EX2  Emergency stop: down stop_loss_pct from entry
      EX9  Three-month check, once: behind the local index by more than
           three_month_lag_pct (null in config turns it off)
      EX8  Six-month review: trend broken or earnings/revenue growth faded

    The short-term exits (EX1 -8%, EX3 RS, EX4 50-day MA, EX5 trailing, EX6
    absence, EX7 one-day drop) were removed: in the 11-year test they sold
    long-term holdings too early. Old records still carry those codes.

    Rules run only on tickers whose prices were refreshed today, so a failed
    download never closes a position at a stale price.
    """
    exit_count = 0
    benchmarks: dict[str, "pd.Series | None"] = {}
    lag_limit = config.get("three_month_lag_pct")
    today_dt = datetime.strptime(today, "%Y-%m-%d")

    def days_since(day: str) -> int:
        return (today_dt - datetime.strptime(day, "%Y-%m-%d")).days

    for ticker, h in history.items():
        df = ohlcv_map.get(ticker)
        if h.get("exited") or df is None or df.empty or h.get("return_pct") is None:
            continue
        reasons: list[str] = []
        ret = h["return_pct"]
        entered = h.get("re_entry_date") or h["first_detected"]

        if ret <= -config["stop_loss_pct"]:
            reasons.append(f"EX2 emergency stop -{config['stop_loss_pct']}% (ret {ret:.1f}%)")

        # Only for entries under the current rules: older ones have passed the
        # three-month mark without ever being checked at it.
        if (
            not reasons and lag_limit is not None
            and h.get("strategy") == STRATEGY
            and "quarter_check" not in h
            and days_since(entered) >= QUARTER_CHECK_DAYS
        ):
            market = h.get("market", "US")
            if market not in benchmarks:
                benchmarks[market] = fetch_benchmark(market, period="1y")
            lag = _lag_vs_index(h, benchmarks[market])
            if lag is None:
                print(f"    [3-month {ticker}] postponed: no index data")
            else:
                h["quarter_check"] = today
                if lag < -lag_limit:
                    reasons.append(f"EX9 3-month check: {lag:.1f}%p vs index")

        if not reasons and days_since(h.get("last_review") or entered) >= REVIEW_INTERVAL_DAYS:
            keep, detail = _review_position(ticker, h, df, config)
            if keep is None:
                print(f"    [review {ticker}] postponed: {detail}")
            elif keep:
                h["last_review"] = today
                h["last_review_note"] = detail
            else:
                reasons.append(f"EX8 6-month review: {detail}")

        if reasons:
            h["exited"] = True
            h["exit_date"] = today
            h["exit_price"] = h["current_price"]
            h["exit_reasons"] = reasons
            exit_count += 1

    if exit_count:
        print(f"  {exit_count} tickers exited")


def _fetch_latest_prices(tickers: list[str]) -> dict[str, float]:
    """
    Batch fetch latest close for a list of tickers via yfinance.
    Returns {ticker: close_price}. Missing tickers are omitted.
    """
    if not tickers:
        return {}
    out: dict[str, float] = {}
    try:
        data = yf.download(
            tickers=" ".join(tickers),
            period="5d",
            interval="1d",
            group_by="ticker",
            auto_adjust=True,
            progress=False,
            threads=True,
        )
    except Exception as e:
        print(f"  [latest prices] download failed: {e}")
        return out
    if len(tickers) == 1:
        t = tickers[0]
        try:
            close = data["Close"].dropna()
            if len(close) > 0:
                out[t] = round(float(close.iloc[-1]), 2)
        except (KeyError, AttributeError):
            pass
        return out
    for t in tickers:
        try:
            close = data[t]["Close"].dropna()
            if len(close) > 0:
                out[t] = round(float(close.iloc[-1]), 2)
        except (KeyError, AttributeError):
            continue
    return out


def _df_ohlcv_to_list(df):
    """Convert OHLCV DataFrame -> lightweight-charts format."""
    out = []
    for idx, row in df.iterrows():
        out.append({
            "time": idx.strftime("%Y-%m-%d"),
            "open": round(float(row["Open"]), 2),
            "high": round(float(row["High"]), 2),
            "low": round(float(row["Low"]), 2),
            "close": round(float(row["Close"]), 2),
            "volume": int(row["Volume"]),
        })
    return out


def _safe_chart_filename(ticker: str) -> str:
    """0700.HK -> 0700_HK (avoid dots in filenames)."""
    return ticker.replace(".", "_")


def main():
    t_start = time.time()
    config = load_config()

    # Run multi-market pipeline (all candidates, not just VCP-detected)
    result_df, market_direction = run_screener(vcp_only=False)

    if result_df.empty:
        print("\nERROR: No results from any market.")
        sys.exit(1)

    rows = result_df.to_dict(orient="records")

    # NaN -> None for JSON
    for r in rows:
        for k, v in r.items():
            if isinstance(v, float) and v != v:
                r[k] = None

    # ---- Composite Score v2 (Phase 1.4-α) ----
    # Preserve v1 in `score_v1`, replace `score` with v2 for downstream consumers.
    # KR/HK fundamentals fallback = 0 (conservative). UI surfaces via `fundamentals_basis`.
    for r in rows:
        r["score_v1"] = r.get("score") or 0.0
        v2 = compute_composite_v2_from_row(r)
        r["score"] = v2["score_v2"]
        r["fundamentals_score"] = v2["fundamentals_score"]
        r["fundamentals_basis"] = v2["fundamentals_basis"]
        r["a1_pts"] = v2["a1_pts"]
        r["qualifies_strict"] = v2["qualifies_strict"]
        r["extended_penalty"] = v2["extended_penalty"]
        r["biotech_caution"] = _is_avoided_industry(r.get("industry"), config)
        r["growth_pass"] = _growth_ok(*_growth_yoy(r), config)

    # ---- Phase 2-3: Trend Template 8/8 hard precondition for `detected` ----
    # Detection previously relied on stage==2 alone, which permitted stocks where
    # SMA200 was not yet rising 5mo (B5 fail) or base showed lower highs/lows
    # (B10 fail). Minervini doctrine treats Trend Template as binary all-or-nothing.
    # Incident: SILA on 2026-05-14 (B5 ✗, B10 ✗, but pct_to_pivot +16.6% Extended).
    TT_REQUIRED_US = [
        "B1_price_above_150_200",
        "B2_sma150_gt_sma200",
        "B3_sma50_gt_150_200",
        "B4_price_above_sma50",
        "B5_sma200_rising_5mo",
        "B6_30pct_above_52w_low",
        "B7_within_25pct_high",
        "R1_rs_70",
    ]
    # Base structure: higher-highs/lower-lows (B10) is a separate pattern integrity
    # check — required additionally to avoid descending bases qualifying as VCP.
    TT_REQUIRED_PATTERN = ["B10_higher_highs_lows"]

    demoted = 0
    for r in rows:
        if not r.get("detected"):
            continue
        rules = r.get("rules") or {}
        tt_fail = [
            rid for rid in TT_REQUIRED_US
            if not (rules.get(rid) or {}).get("passed", False)
        ]
        pattern_fail = [
            rid for rid in TT_REQUIRED_PATTERN
            if not (rules.get(rid) or {}).get("passed", False)
        ]
        if tt_fail or pattern_fail:
            r["detected"] = False
            r["detection_demoted_reason"] = (
                f"Trend Template / pattern incomplete: "
                f"{','.join(tt_fail + pattern_fail)}"
            )
            demoted += 1
    if demoted:
        print(f"  Phase 2-3: demoted {demoted} detections (Trend Template incomplete)")

    # Sort: rules_passed desc, then composite score (v2) desc
    rows.sort(key=lambda x: (-(x.get("rules_passed") or 0), -(x.get("score") or 0)))

    detected_count = sum(1 for r in rows if r.get("detected"))
    total = len(rows)

    # Market breakdown
    market_counts: dict[str, dict] = {}
    for r in rows:
        m = r.get("market", "US")
        if m not in market_counts:
            market_counts[m] = {"total": 0, "detected": 0}
        market_counts[m]["total"] += 1
        if r.get("detected"):
            market_counts[m]["detected"] += 1

    print(f"\n{'='*50}")
    print(f"  RESULTS: {detected_count} VCP detected / {total} total")
    for m, c in market_counts.items():
        print(f"    {m}: {c['detected']} detected / {c['total']} total")
    print(f"{'='*50}")

    # Update detection history for backtest tracking
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # ---- Score Snapshot (Phase 1.4-α — forward backtest data) ----
    # Capture v1/v2 scores + price for ALL candidates today so 30/60/90d returns
    # can be backtested in the future (N=426 vs detection_history N=11~36).
    snapshot = {
        "date": today,
        "ticker_count": len(rows),
        "tickers": {
            r["ticker"]: {
                "score_v1": r.get("score_v1"),
                "score_v2": r.get("score"),
                "fundamentals_score": r.get("fundamentals_score"),
                "fundamentals_basis": r.get("fundamentals_basis"),
                "a1_pts": r.get("a1_pts"),
                "current_price": r.get("current_price"),
                "market": r.get("market"),
                "rules_passed": r.get("rules_passed"),
                "detected": bool(r.get("detected")),
            }
            for r in rows
        },
    }
    (SNAPSHOT_DIR / f"{today}.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    previous_uptrends = _load_previous_uptrends()
    history = _update_detection_history(rows, today, config, previous_uptrends)
    _save_uptrends(rows, previous_uptrends)

    # Write results.json (after history, which adds entry_blocked_reason to rows)
    (DATA_DIR / "results.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    history_detected = sum(1 for v in history.values() if v.get("first_detected"))
    print(f"\nDetection history: {history_detected} tickers tracked")

    # Write meta.json
    meta = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "total_candidates": total,
        "vcp_detected": detected_count,
        "min_rs": config.get("min_rs", 70),
        "markets": market_counts,
        "market_direction": market_direction,
        "runtime_sec": round(time.time() - t_start, 1),
    }
    (DATA_DIR / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Chart JSONs for top N detected tickers
    detected_tickers = [r["ticker"] for r in rows if r.get("detected")][:TOP_CHART_N]
    if detected_tickers:
        print(f"\nDownloading chart OHLCV for {len(detected_tickers)} tickers...")
        chart_ohlcv = fetch_ohlcv(detected_tickers, period="1y")

        # Download benchmarks for RS Line overlay
        market_map = {r["ticker"]: r.get("market", "US") for r in rows if r.get("detected")}
        benchmarks: dict[str, pd.Series] = {}
        for mkt in set(market_map.values()):
            b = fetch_benchmark(mkt, period="1y")
            if b is not None:
                benchmarks[mkt] = b

        for t in detected_tickers:
            if t not in chart_ohlcv:
                continue
            df = chart_ohlcv[t].iloc[-252:]
            # Flatten yfinance MultiIndex columns (occurs intermittently when batch-downloading)
            if isinstance(df.columns, pd.MultiIndex):
                df = df.copy()
                df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
            if "Close" not in df.columns:
                continue
            # RS Line: stock/benchmark ratio normalized to start at 100
            rs_line_data: list[dict] = []
            mkt = market_map.get(t, "US")
            if mkt in benchmarks:
                stock_c = df["Close"].squeeze()
                bench_c = benchmarks[mkt]
                aligned = pd.DataFrame({"s": stock_c, "b": bench_c}).dropna()
                if len(aligned) > 10:
                    ratio = aligned["s"] / aligned["b"]
                    ratio_norm = ratio / ratio.iloc[0] * 100
                    for idx, val in ratio_norm.items():
                        rs_line_data.append({
                            "time": idx.strftime("%Y-%m-%d"),
                            "value": round(float(val), 2),
                        })

            payload = {
                "ticker": t,
                "ohlcv": _df_ohlcv_to_list(df),
                "rs_line": rs_line_data,
            }
            fname = _safe_chart_filename(t)
            (CHARTS_DIR / f"{fname}.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )

    # Clean up old chart JSONs not in top N
    keep = set(_safe_chart_filename(t) for t in detected_tickers)
    for f in CHARTS_DIR.glob("*.json"):
        if f.stem not in keep:
            f.unlink()

    # Financial data for detected (hard gate) + Primary 12+ (soft gate) tickers.
    # Soft-gate tickers also get full financial cards so /screener/[ticker]
    # and /research/[ticker] both have data without on-demand fetches.
    PRIMARY_IDS_FOR_FIN = [
        "A1_ud_vol_ratio", "B1_price_above_150_200", "B2_sma150_gt_sma200",
        "B3_sma50_gt_150_200", "B4_price_above_sma50", "B5_sma200_rising_5mo",
        "B6_30pct_above_52w_low", "B7_within_25pct_high", "R1_rs_70",
        "L1_liquidity_gate", "E7_roe",
        "F1_outperform_1y", "H4_ni_cagr_3y",
    ]
    softgate_tickers = []
    for r in rows:
        rules_dict = r.get("rules") or {}
        passed = sum(
            1 for rid in PRIMARY_IDS_FOR_FIN
            if rules_dict.get(rid, {}).get("passed")
        )
        if passed >= 12 and r["ticker"] not in detected_tickers:
            softgate_tickers.append(r["ticker"])

    fin_targets = detected_tickers + softgate_tickers
    if fin_targets:
        print(f"\nFetching financials for {len(fin_targets)} tickers "
              f"({len(detected_tickers)} detected + {len(softgate_tickers)} soft-gate, "
              f"with rate limit delay)...")
        fin_count = 0
        for i, t in enumerate(fin_targets):
            if i > 0:
                time.sleep(2)  # 2s delay between requests to avoid Yahoo rate limit
            fin = fetch_ticker_financials(t)
            if fin:
                fname = _safe_chart_filename(t)
                (FIN_DIR / f"{fname}.json").write_text(
                    json.dumps(fin, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                fin_count += 1
        print(f"  {fin_count} financial profiles saved")
        # Clean up old
        fin_keep = set(_safe_chart_filename(t) for t in fin_targets)
        for f in FIN_DIR.glob("*.json"):
            if f.stem not in fin_keep:
                f.unlink()

    elapsed = round(time.time() - t_start, 1)
    meta["runtime_sec"] = elapsed
    (DATA_DIR / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"\nDone in {elapsed}s")
    print(f"  -> {DATA_DIR / 'results.json'}")
    print(f"  -> {DATA_DIR / 'meta.json'}")
    print(f"  -> {len(detected_tickers)} chart files in {CHARTS_DIR}")


if __name__ == "__main__":
    main()
