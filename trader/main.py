"""테마별 자동매매 (가상 매매 전용 초안).

    py -m trader.main run       오늘 미국 정규장 동안 실행. 장이 없으면 바로 끝난다
    py -m trader.main status    전략별 성과와 실계좌 검토 기준
    py -m trader.main halt      비상 정지 (새 매수만 막고 손절은 계속)
    py -m trader.main resume    정지 해제

실제 주문을 보내는 코드는 없다. config.json의 mode가 paper가 아니면 실행을 거부한다.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

from trader import agents, book as bk, risk
from trader.feed import ET, Feed, toss
from trader.notify import send

POLL_SECONDS = 20
HALT = bk.HOME / "HALT"
log = logging.getLogger("trader")


def load_config() -> dict:
    cfg = json.loads((Path(__file__).parent / "config.json").read_text(encoding="utf-8"))
    if cfg["mode"] != "paper":
        sys.exit("이 초안은 가상 매매(paper)만 지원합니다. 실제 주문 기능은 없습니다.")
    return cfg


class Session:
    def __init__(self, feed, config: dict, book: dict, day: date, start: datetime, end: datetime, notify=send):
        self.feed, self.cfg, self.book, self.notify = feed, config["sleeves"], book, notify
        self.day, self.iso, self.start, self.end = day, day.isoformat(), start, end
        self.max_age = timedelta(days=config["max_signal_age_days"])
        fee = feed.us_commission(day, config["commission_fallback"])
        self.broker = bk.PaperBroker(book, fee, config["slippage"])
        self.setups: dict[str, dict] = {}

    def _sleeve(self, name: str) -> dict:
        return self.book["sleeves"][name]

    def _buy(self, name: str, symbol: str, price: float, stop: float | None, reason: str, prices: dict) -> bool:
        qty, why = risk.size(self.book, name, self.cfg[name], symbol, price, stop, prices)
        if not qty:
            log.info("매수 안 함: %s %s | %s", name, symbol, why)
            return False
        self.notify(self.broker.buy(name, symbol, qty, price, self.iso, stop, reason))
        bk.save(self.book)
        return True

    def _sell(self, name: str, symbol: str, price: float, reason: str) -> None:
        self.notify(self.broker.sell(name, symbol, price, self.iso, reason))
        bk.save(self.book)

    def daily(self, now: datetime) -> None:
        """장투와 스윙: 전날까지의 일봉과 스크리너로 하루 한 번 판단한다."""
        if self.book.get("daily_done") == self.iso:
            return
        data = self.feed.screener()
        updated = datetime.fromisoformat(data["updated_at"])
        spy = self.feed.daily("SPY", self.day)
        for name in ("hold", "swing"):
            sleeve = self._sleeve(name)
            prices = self.feed.prices(list(sleeve["positions"]))
            for sym, pos in list(sleeve["positions"].items()):
                if sym not in prices:
                    log.warning("시세 없음, 판단 보류: %s", sym)
                    continue
                bars = self.feed.daily(sym, self.day)
                why = (agents.hold_exit(sym, pos, data["history"], bars, self.cfg[name]["stop_pct"])
                       if name == "hold" else agents.swing_exit(pos, bars))
                if why:
                    self._sell(name, sym, prices[sym], why)
        if now - updated > self.max_age:
            self.notify(f"스크리너 데이터가 오래되어 새로 사지 않습니다 ({updated:%Y-%m-%d})")
        else:
            ideas = [("hold", i) for i in agents.hold_entries(self._sleeve("hold"), data["history"], self.day)]
            ideas += [("swing", i) for i in agents.swing_entries(
                self._sleeve("swing"), data["rows"], updated.astimezone(ET).date().isoformat(), spy, self.cfg["swing"])]
            held = [s for v in self.book["sleeves"].values() for s in v["positions"]]
            prices = self.feed.prices([i.symbol for _, i in ideas] + held)
            for name, i in ideas:
                price = prices.get(i.symbol)
                if price is None:
                    log.warning("시세 없음, 매수 안 함: %s", i.symbol)
                elif name == "swing" and agents.too_extended(price, data["rows"], i.symbol, self.cfg["swing"]):
                    log.info("매수 안 함: %s 피벗보다 너무 높음", i.symbol)
                else:
                    self._buy(name, i.symbol, price, price * (1 - i.stop_pct / 100) if i.stop_pct else None, i.reason, prices)
        self.book["daily_done"] = self.iso
        bk.save(self.book)

    def prepare_day(self) -> None:
        """데이: 시초 5분 구간과 평소(직전 14거래일) 같은 시간대 거래량을 비교한다."""
        cfg, sleeve = self.cfg["day"], self._sleeve("day")
        if sleeve.get("day") != self.iso:
            sleeve.update(day=self.iso, day_done=[], day_start_equity=risk.equity(sleeve, {}))
        if not cfg["enabled"]:
            return
        n = cfg["opening_minutes"]
        past = [b["t"].date() for b in self.feed.daily("SPY", self.day)][-14:]
        for sym in cfg["universe"]:
            rng = agents.opening_range(self.feed.minutes(sym, self.start + timedelta(minutes=n), n), self.start, n)
            if not rng or rng["c"] <= rng["o"]:
                continue
            volumes = []
            for d in past:
                s = datetime.combine(d, self.start.timetz())
                r = agents.opening_range(self.feed.minutes(sym, s + timedelta(minutes=n), n), s, n)
                if r:
                    volumes.append(r["v"])
            setup = agents.orb_setup(rng, sum(volumes) / len(volumes) if volumes else None, cfg["min_rvol"])
            if setup:
                self.setups[sym] = setup
        log.info("데이 후보: %s", ", ".join(f"{s} 돌파가 {x['level']:.2f} 거래량 {x['rvol']:.1f}배"
                                          for s, x in self.setups.items()) or "없음")

    def flat_time(self) -> datetime:
        return self.end - timedelta(minutes=self.cfg["day"]["flat_minutes_before_close"])

    def tick(self, now: datetime) -> None:
        """장중 감시: 모든 전략의 손절, 데이 진입과 마감 전 청산."""
        self.book["halted"] = HALT.exists()
        day = self._sleeve("day")
        held = [s for v in self.book["sleeves"].values() for s in v["positions"]]
        prices = self.feed.prices(held + list(self.setups) + ["SPY"])
        for name, sleeve in self.book["sleeves"].items():
            for sym, pos in list(sleeve["positions"].items()):
                price = prices.get(sym)
                if price is None:
                    continue
                pos["last"] = price
                if pos["stop"] and price <= pos["stop"]:
                    self._sell(name, sym, price, f"손절가 {pos['stop']:.2f} 도달")
                elif name == "day" and (now >= self.flat_time() or pos["date"] != self.iso):
                    self._sell(name, sym, price, "당일 청산")
        if now < self.flat_time():
            for sym, x in self.setups.items():
                price = prices.get(sym)
                if sym in day["day_done"] or price is None or price <= x["level"]:
                    continue
                day["day_done"].append(sym)   # 종목당 하루 한 번만 시도한다
                if price > x["level"] * (1 + self.cfg["day"]["max_chase"]):
                    log.info("매수 안 함: %s 돌파가보다 너무 높음", sym)
                    continue
                self._buy("day", sym, price, x["stop"], f"시초 5분 고가 {x['level']:.2f} 돌파, 거래량 {x['rvol']:.1f}배", prices)
        if "SPY" in prices:
            bk.mark(self.book, prices, self.iso)
        bk.save(self.book)


def run() -> None:
    config = load_config()
    feed = Feed()
    found = feed.session(datetime.now(ET))
    if not found:
        log.info("2시간 안에 열리는 미국 정규장이 없습니다.")
        return
    day, start, end = found
    ready = start + timedelta(minutes=config["sleeves"]["day"]["opening_minutes"], seconds=20)
    wait = (ready - datetime.now(ET)).total_seconds()
    if wait > 0:
        log.info("미국장 %s 대기, %.0f분 뒤 시작", day, wait / 60)
        time.sleep(wait)
    s = Session(feed, config, bk.load(config), day, start, end)
    prepared = False
    while datetime.now(ET) < end:
        try:
            if not prepared:
                s.tick(datetime.now(ET))   # 후보 준비보다 보유 종목 손절이 먼저다
                s.prepare_day()
                prepared = True
            s.tick(datetime.now(ET))
            s.daily(datetime.now(ET))
        except (requests.RequestException, toss.TossError) as e:
            # 끊김 한 번으로 손절 감시가 멈추지 않게 한다.
            log.warning("통신 오류, 다시 시도합니다: %s", e if isinstance(e, toss.TossError) else type(e).__name__)
        time.sleep(POLL_SECONDS)
    send("장 마감\n" + summary(s.book, config))


def summary(book: dict, config: dict) -> str:
    lines = []
    for name, s in book["sleeves"].items():
        if not s["curve"]:
            lines.append(f"{name}: 기록 없음")
            continue
        first, last = s["curve"][0], s["curve"][-1]
        ret, spy = last[1] / s["start"] - 1, last[2] / first[2] - 1
        days = (date.fromisoformat(last[0]) - date.fromisoformat(first[0])).days
        wins = sum(t["return"] > 0 for t in s["trades"])
        rate = f", 승률 {wins / len(s['trades']):.0%}" if s["trades"] else ""
        lines.append(f"{name}: {ret:+.2%} (같은 기간 SPY {spy:+.2%}), 보유 {len(s['positions'])}종목, 청산 {len(s['trades'])}건{rate}"
                     f" | {bk.verdict(s, config['sleeves'][name]['gate'], days, ret - spy)}")
    return "\n".join(lines)


def main() -> None:
    bk.HOME.mkdir(parents=True, exist_ok=True)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=[
        logging.StreamHandler(sys.stdout), logging.FileHandler(bk.HOME / "trader.log", encoding="utf-8")])
    parser = argparse.ArgumentParser(description="테마별 자동매매 (가상 매매 전용)")
    parser.add_argument("command", choices=["run", "status", "halt", "resume"])
    command = parser.parse_args().command
    if command == "halt":
        HALT.touch()
        print("새 매수를 멈췄습니다. 보유 종목의 손절과 청산은 계속됩니다.")
    elif command == "resume":
        HALT.unlink(missing_ok=True)
        print("정지를 해제했습니다.")
    elif command == "status":
        config = load_config()
        print(("비상 정지 중\n" if HALT.exists() else "") + summary(bk.load(config), config))
    else:
        try:
            run()
        except toss.TossError as e:
            sys.exit(str(e))


if __name__ == "__main__":
    main()
