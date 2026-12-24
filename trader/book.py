"""가상 계좌 장부. ~/.toss/trader/book.json에 저장한다 (저장소 밖)."""
from __future__ import annotations

import json
import os

from trader.feed import toss
from trader.risk import equity

HOME = toss.HOME / "trader"
PATH = HOME / "book.json"


def new_book(config: dict) -> dict:
    return {"halted": False, "sleeves": {
        n: {"cash": float(c["capital_usd"]), "start": float(c["capital_usd"]), "positions": {}, "trades": [], "curve": []}
        for n, c in config["sleeves"].items()}}


def load(config: dict) -> dict:
    # 손상된 장부를 새 장부로 덮어쓰지 않도록, 파일이 없을 때만 새로 만든다.
    return json.loads(PATH.read_text(encoding="utf-8")) if PATH.exists() else new_book(config)


def save(book: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(book, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, PATH)


class PaperBroker:
    """가상 체결. 현재가에 슬리피지와 수수료를 더한다."""

    def __init__(self, book: dict, commission: float, slippage: float):
        self.book, self.fee, self.slip = book, commission, slippage

    def buy(self, name: str, symbol: str, qty: int, price: float, day: str, stop: float | None, reason: str) -> str:
        s = self.book["sleeves"][name]
        fill = price * (1 + self.slip)
        s["cash"] -= qty * fill * (1 + self.fee)
        s["positions"][symbol] = {"qty": qty, "entry": fill, "date": day, "stop": stop, "last": price, "reason": reason}
        return f"[가상 매수] {name} {symbol} {qty}주 @ {fill:.2f}" + (f" 손절 {stop:.2f}" if stop else "") + f" | {reason}"

    def sell(self, name: str, symbol: str, price: float, day: str, reason: str) -> str:
        s = self.book["sleeves"][name]
        p = s["positions"].pop(symbol)
        fill = price * (1 - self.slip)
        s["cash"] += p["qty"] * fill * (1 - self.fee)
        ret = fill * (1 - self.fee) / (p["entry"] * (1 + self.fee)) - 1
        s["trades"].append({"symbol": symbol, "qty": p["qty"], "entry_date": p["date"], "entry": p["entry"],
                            "exit_date": day, "exit": fill, "return": ret, "reason": reason})
        return f"[가상 매도] {name} {symbol} {p['qty']}주 @ {fill:.2f} ({ret:+.1%}) | {reason}"


def mark(book: dict, prices: dict[str, float], day: str) -> None:
    """하루 한 줄씩 평가액과 SPY를 남긴다. 같은 날은 덮어쓴다."""
    for s in book["sleeves"].values():
        for sym, p in s["positions"].items():
            p["last"] = prices.get(sym, p["last"])
        row = [day, round(equity(s, prices), 2), prices["SPY"]]
        s["curve"] = [r for r in s["curve"] if r[0] != day] + [row]


def verdict(sleeve: dict, gate: dict, days: int, vs_spy: float) -> str:
    n = len(sleeve["trades"])
    if n < gate["min_trades"] or days < gate["min_days"]:
        return f"검증 중 (거래 {n}/{gate['min_trades']}건, {days}/{gate['min_days']}일)"
    return "실계좌 검토 가능" if vs_spy > 0 else "SPY에 뒤처짐: 실계좌 불가"
