"""시세와 스크리너 데이터 (조회 전용). 토스 인증은 scripts/toss.py를 그대로 쓴다."""
from __future__ import annotations

import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import toss  # noqa: E402

# 주문 경로는 넣지 않는다. TossReader.get은 이 목록 밖의 요청을 거부한다.
toss.READ_PATHS |= {"/api/v1/candles", "/api/v1/market-calendar/US", "/api/v1/commissions"}
ET = ZoneInfo("America/New_York")


def parse_candles(rows: list[dict]) -> list[dict]:
    """토스 봉(최신순, 문자열)을 시간순 숫자로 바꾼다. t는 미국 동부 시간이다."""
    out = [{"t": datetime.fromisoformat(r["timestamp"]).astimezone(ET),
            "o": float(r["openPrice"]), "h": float(r["highPrice"]), "l": float(r["lowPrice"]),
            "c": float(r["closePrice"]), "v": float(r["volume"])} for r in rows]
    return sorted(out, key=lambda b: b["t"])


def find_session(calendar: dict, now: datetime) -> tuple[date, datetime, datetime] | None:
    """지금 진행 중이거나 2시간 안에 열리는 정규장 (미국 날짜, 시작, 종료)."""
    for key in ("previousBusinessDay", "today", "nextBusinessDay"):
        regular = (calendar.get(key) or {}).get("regularMarket")
        if not regular:
            continue
        start, end = (datetime.fromisoformat(regular[k]).astimezone(ET) for k in ("startTime", "endTime"))
        if start - timedelta(hours=2) <= now < end:
            return start.date(), start, end
    return None


class PooledReader(toss.TossReader):
    """연결을 재사용한다. 요청마다 새로 연결하면 이 PC에서 약 1초씩 걸려 시초 돌파를 놓친다."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self._http = requests.Session()
        self._http.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=10))

    def _send(self, method: str, path: str, **kw) -> requests.Response:
        for attempt in range(6):
            res = self._http.request(method, toss.BASE + path, timeout=15, allow_redirects=False, **kw)
            if res.status_code != 429 or attempt == 5:
                return res
            try:
                wait = float(res.headers.get("Retry-After", ""))
            except ValueError:
                wait = 2 ** attempt
            time.sleep(min(max(wait, 0.2), 30))
        raise AssertionError("unreachable")


class Feed:
    def __init__(self):
        reader, self._accounts = toss.connect()
        self.api = PooledReader(reader._id, reader._secret)

    def session(self, now: datetime):
        return find_session(self.api.get("/api/v1/market-calendar/US"), now)

    def prices(self, symbols: list[str]) -> dict[str, float]:
        return {s: float(p) for s, p in self.api.prices(sorted(set(symbols))).items()}

    def daily(self, symbol: str, before_day: date) -> list[dict]:
        """before_day 전날까지 확정된 일봉 (최대 약 200개)."""
        rows = self.api.get("/api/v1/candles", symbol=symbol, interval="1d", count=200)["candles"]
        return [b for b in parse_candles(rows) if b["t"].date() < before_day]

    def minutes(self, symbol: str, until: datetime, count: int = 200) -> list[dict]:
        """until까지의 1분봉. t는 봉이 끝난 시각이라 09:30~09:31 봉은 09:31이다."""
        return parse_candles(self.api.get("/api/v1/candles", symbol=symbol, interval="1m", count=count,
                                          before=until.isoformat())["candles"])

    def us_commission(self, day: date, fallback: float) -> float:
        for r in self.api.get("/api/v1/commissions", self._accounts[0]["accountSeq"]):
            if r["marketCountry"] == "US" and (r["startDate"] or "") <= day.isoformat() <= (r["endDate"] or "9999"):
                return float(r["commissionRate"])
        return fallback

    def screener(self) -> dict:
        load = toss._public_json
        return {"updated_at": load("web/public/data/meta.json")["updated_at"],
                "rows": load("web/public/data/results.json"),
                "history": load("web/public/data/detection_history.json")}
