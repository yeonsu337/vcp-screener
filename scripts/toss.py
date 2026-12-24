"""토스증권 Open API 조회 도구 (읽기 전용).

    py scripts/toss.py setup    키 저장 (최초 1회)
    py scripts/toss.py          잔고, 보유 종목, 스크리너 상태 비교
    py scripts/toss.py plan     오늘의 주문안 (전송하지 않음)
    py scripts/toss.py plan --budget 10000   전략에 쓸 총액을 USD로 지정

주문 기능은 없다. 토큰 발급을 빼면 READ_PATHS의 GET 요청만 보낸다.
이 저장소는 공개이므로 키와 토큰은 저장소 밖(~/.toss)에 두고, 계좌 정보는
화면에만 출력한다. 토스는 등록된 IP만 허용하므로 GitHub Actions나 Vercel이 아닌
본인 PC에서 실행한다.

문서: https://openapi.tossinvest.com/openapi-docs/overview.md
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import requests

BASE = "https://openapi.tossinvest.com"
HOME = Path.home() / ".toss"
# 매일 자동으로 갱신되는 main의 공개 데이터를 읽는다. 로컬 사본은 오래됐을 수 있다.
SCREENER = "https://raw.githubusercontent.com/yeonsu337/vcp-screener/main"
READ_PATHS = {
    "/api/v1/accounts",
    "/api/v1/holdings",
    "/api/v1/buying-power",
    "/api/v1/sellable-quantity",
    "/api/v1/prices",
    "/api/v1/exchange-rate",
}
STRATEGY = "growth_hold"   # run_daily.py가 새 규칙으로 산 종목에 붙이는 표시
# 규칙은 추세 목록에 새로 들어온 날 사는 것이다. 주말을 넘긴 신호까지만 인정한다.
ENTRY_WINDOW_DAYS = 4
CURRENCY = {"US": "USD", "KR": "KRW"}
HINTS = {
    "access_denied": "이 PC의 공인 IP를 토스증권 PC 웹 설정 > Open API > 허용 IP 관리에 등록하세요.",
    "ip-not-allowed": "이 PC의 공인 IP를 토스증권 PC 웹 설정 > Open API > 허용 IP 관리에 등록하세요.",
    "invalid_client": "키가 잘못되었습니다. setup을 다시 실행해 복사 버튼으로 복사한 값을 넣으세요.",
}


class TossError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code = status, code
        hint = HINTS.get(code)
        super().__init__(f"HTTP {status} {code}: {message}" + (f"\n-> {hint}" if hint else ""))


def _error(res: requests.Response) -> TossError:
    try:
        body = res.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    err = body.get("error")
    if isinstance(err, dict):
        return TossError(res.status_code, str(err.get("code")), str(err.get("message", "")))
    return TossError(res.status_code, str(err or "unknown"), str(body.get("error_description", "")))


def _write_private(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class TossReader:
    def __init__(self, client_id: str, client_secret: str, home: Path = HOME):
        self._id, self._secret = client_id, client_secret
        self._token_file = home / "token.json"

    def _send(self, method: str, path: str, **kw) -> requests.Response:
        for attempt in range(4):
            res = requests.request(method, BASE + path, timeout=15, allow_redirects=False, **kw)
            if res.status_code != 429 or attempt == 3:
                return res
            try:
                wait = float(res.headers.get("Retry-After", ""))
            except ValueError:
                wait = 2 ** attempt
            time.sleep(min(max(wait, 0), 30))
        raise AssertionError("unreachable")

    def _token(self, renew: bool = False) -> str:
        # 새 토큰을 발급하면 이전 토큰이 즉시 무효가 되므로 만료 전까지 재사용한다.
        saved = _read(self._token_file)
        if not renew and saved.get("client_id") == self._id and saved.get("expires_at", 0) > time.time() + 60:
            return saved["access_token"]
        res = self._send("POST", "/oauth2/token", data={
            "grant_type": "client_credentials",
            "client_id": self._id,
            "client_secret": self._secret,
        })
        if res.status_code != 200:
            raise _error(res)
        body = res.json()
        _write_private(self._token_file, {
            "client_id": self._id,
            "access_token": body["access_token"],
            "expires_at": time.time() + int(body["expires_in"]),
        })
        return body["access_token"]

    def get(self, path: str, account: int | None = None, **params):
        if path not in READ_PATHS:
            raise ValueError(f"허용되지 않은 경로: {path}")
        for renew in (False, True):
            headers = {"Authorization": f"Bearer {self._token(renew)}"}
            if account is not None:
                headers["X-Tossinvest-Account"] = str(account)
            res = self._send("GET", path, headers=headers, params=params)
            if res.status_code != 401:
                break
        if res.status_code != 200:
            raise _error(res)
        return res.json()["result"]

    def accounts(self) -> list[dict]:
        return self.get("/api/v1/accounts")

    def holdings(self, account: int) -> list[dict]:
        return self.get("/api/v1/holdings", account)["items"]

    def cash(self, account: int, currency: str) -> Decimal:
        return Decimal(self.get("/api/v1/buying-power", account, currency=currency)["cashBuyingPower"])

    def sellable(self, account: int, symbol: str) -> Decimal:
        return Decimal(self.get("/api/v1/sellable-quantity", account, symbol=symbol)["sellableQuantity"])

    def prices(self, symbols: list[str]) -> dict[str, Decimal]:
        if not symbols:
            return {}
        rows = self.get("/api/v1/prices", symbols=",".join(symbols))
        return {p["symbol"]: Decimal(p["lastPrice"]) for p in rows}

    def krw_per_usd(self) -> Decimal:
        rate = self.get("/api/v1/exchange-rate", baseCurrency="USD", quoteCurrency="KRW")["rate"]
        return Decimal(rate)


def _public_json(path: str) -> dict:
    res = requests.get(f"{SCREENER}/{path}", timeout=15)
    res.raise_for_status()
    return res.json()


def find_entry(item: dict, history: dict) -> dict | None:
    symbol = item["symbol"].upper()
    keys = [f"{symbol}.KS", f"{symbol}.KQ"] if item["marketCountry"] == "KR" else [symbol, symbol.replace(".", "-")]
    return next((history[k] for k in keys if k in history), None)


def toss_symbol(ticker: str, market: str) -> str:
    return ticker.split(".")[0] if market == "KR" else ticker.replace("-", ".")


def screener_status(item: dict, history: dict) -> str:
    entry = find_entry(item, history)
    if entry is None:
        return "기록 없음"
    return "청산됨" if entry.get("exited") else "보유 중"


def report(items: list[dict], history: dict, stop_pct: float) -> list[str]:
    lines = []
    for i in items:
        rate = Decimal(i["profitLoss"]["rate"]) * 100
        line = (f"{i['symbol']:<8} {i['name']} | 수량 {i['quantity']} | 평단 {i['averagePurchasePrice']}"
                f" | 현재가 {i['lastPrice']} {i['currency']} | {rate:+.1f}% | 스크리너: {screener_status(i, history)}")
        if rate <= -Decimal(str(stop_pct)):
            line += f" | 손절 기준(-{stop_pct}%) 도달"
        lines.append(line)
    return lines


def plan_sells(items: list[dict], history: dict, stop_pct: float) -> list[dict]:
    """새 규칙으로 산 종목 중 매도 기준에 닿은 것. 나머지 보유 종목은 건드리지 않는다."""
    sells = []
    for i in items:
        entry = find_entry(i, history)
        if not entry or entry.get("strategy") != STRATEGY:
            continue
        rate = Decimal(i["profitLoss"]["rate"]) * 100
        if entry.get("exited"):
            reason = f"스크리너 매도 {entry['exit_date']}: {'; '.join(entry['exit_reasons'])}"
        elif rate <= -Decimal(str(stop_pct)):
            reason = f"내 평단 기준 {rate:.1f}% (손절 -{stop_pct}%)"
        else:
            continue
        sells.append({"item": i, "reason": reason})
    return sells


def buy_signals(items: list[dict], history: dict, today: date) -> list[dict]:
    """아직 보유하지 않은 새 규칙의 최근 매수 신호. 상대강도가 높은 순."""
    held = {(i["marketCountry"], i["symbol"].upper()) for i in items}
    signals = []
    for ticker, h in history.items():
        market = h.get("market", "US")
        symbol = toss_symbol(ticker, market)
        if h.get("exited") or h.get("strategy") != STRATEGY or (market, symbol) in held:
            continue
        if today - date.fromisoformat(h["first_detected"]) > timedelta(days=ENTRY_WINDOW_DAYS):
            continue
        signals.append({"symbol": symbol, "market": market, "entry": h})
    return sorted(signals, key=lambda s: -(s["entry"].get("rs_rating") or 0))


def size_buys(signals: list[dict], prices: dict, slot: dict, cash: dict) -> list[dict]:
    """종목당 금액 안에서 정수 주식 수를 정하고, 현금이 모자라면 부족액을 남긴다."""
    left = dict(cash)
    out = []
    for s in signals:
        row = {**s, "quantity": 0, "price": None, "short": Decimal(0), "note": ""}
        out.append(row)
        currency = CURRENCY.get(s["market"])
        if currency is None:
            row["note"] = "토스증권 Open API가 지원하지 않는 시장"
            continue
        price = prices.get(s["symbol"])
        if not price:
            row["note"] = "토스에서 시세를 찾지 못함"
            continue
        row["price"], row["currency"] = price, currency
        row["quantity"] = int(slot[currency] // price)
        if row["quantity"] == 0:
            row["note"] = f"1주 가격이 종목당 금액 {slot[currency]:,.2f} {currency}보다 큼"
            continue
        cost = row["quantity"] * price
        row["short"] = max(cost - max(left[currency], Decimal(0)), Decimal(0))
        left[currency] -= cost
    return out


def show_plan(toss: TossReader, account: dict, history: dict, config: dict, budget: Decimal | None) -> None:
    seq = account["accountSeq"]
    items = toss.holdings(seq)
    cash = {c: toss.cash(seq, c) for c in ("USD", "KRW")}
    fx = toss.krw_per_usd()
    if budget is None:
        value = {c: sum((Decimal(i["marketValue"]["amount"]) for i in items if i["currency"] == c), Decimal(0))
                 for c in cash}
        budget = cash["USD"] + value["USD"] + (cash["KRW"] + value["KRW"]) / fx
    slots = config["max_active"]
    slot = {"USD": budget / slots, "KRW": budget * fx / slots}
    print(f"\n계좌 ****{account['accountNo'][-4:]} 주문안 (전송하지 않음)")
    print(f"운용 금액 {budget:,.2f} USD / {slots}종목 = 종목당 {slot['USD']:,.2f} USD (1 USD = {fx:,.2f} KRW)")

    print("\n[매도]")
    sells = plan_sells(items, history, config["stop_loss_pct"])
    for s in sells:
        i = s["item"]
        print(f"{i['symbol']} {i['name']} | {toss.sellable(seq, i['symbol'])}주 | 현재가 {i['lastPrice']} {i['currency']}"
              f" | {s['reason']}")
    if not sells:
        print("없음")

    print("\n[매수]")
    signals = buy_signals(items, history, datetime.now(timezone.utc).date())
    prices = toss.prices([s["symbol"] for s in signals if s["market"] in CURRENCY])
    buys = size_buys(signals, prices, slot, cash)
    for b in buys:
        name = f"{b['symbol']} {b['entry'].get('company', '')} (신호 {b['entry']['first_detected']})"
        if b["note"]:
            print(f"{name} | 제외: {b['note']}")
            continue
        line = f"{name} | {b['quantity']}주 | 현재가 {b['price']} {b['currency']} | 약 {b['quantity'] * b['price']:,.2f} {b['currency']}"
        first = b["entry"].get("detection_price")
        if first:
            line += f" | 신호가 대비 {(b['price'] / Decimal(str(first)) - 1) * 100:+.1f}%"
        if b["short"]:
            line += f" | 현금 부족 {b['short']:,.2f} {b['currency']}"
        print(line)
    if not buys:
        print("없음")
    others = [i["symbol"] for i in items if (find_entry(i, history) or {}).get("strategy") != STRATEGY]
    if others:
        print(f"\n새 규칙으로 산 종목이 아니라 매도 판단에서 뺀 보유 종목: {len(others)}개")


def warn_if_stale(updated_at: str, now: datetime) -> None:
    age = now - datetime.fromisoformat(updated_at)
    if age > timedelta(days=ENTRY_WINDOW_DAYS):
        print(f"주의: 스크리너가 {age.days}일째 갱신되지 않았습니다. 매도·매수 신호가 빠졌을 수 있습니다.")


def setup() -> None:
    print("토스증권 PC 웹 설정 > Open API에서 발급한 값을 붙여넣으세요. 화면에는 표시되지 않습니다.")
    client_id = getpass.getpass("client_id: ").strip()
    secret = getpass.getpass("client_secret: ").strip()
    if not client_id or not secret:
        sys.exit("값이 비어 있어 저장하지 않았습니다.")
    _write_private(HOME / "credentials.json", {"client_id": client_id, "client_secret": secret})
    print(f"저장했습니다: {HOME / 'credentials.json'}")


def connect() -> tuple[TossReader, list[dict]]:
    cred = _read(HOME / "credentials.json")
    if not cred:
        sys.exit("저장된 키가 없습니다. 먼저 setup을 실행하세요.")
    toss = TossReader(cred["client_id"], cred["client_secret"])
    accounts = toss.accounts()
    if not accounts:
        sys.exit("연결은 됐지만 조회할 수 있는 종합 계좌가 없습니다.")
    return toss, accounts


def show() -> None:
    toss, accounts = connect()
    history = _public_json("web/public/data/detection_history.json")
    stop_pct = _public_json("config.json")["stop_loss_pct"]
    for acc in accounts:
        seq = acc["accountSeq"]
        print(f"\n계좌 ****{acc['accountNo'][-4:]} 연결 성공")
        print(f"매수 가능 현금: {toss.cash(seq, 'KRW'):,} KRW / {toss.cash(seq, 'USD'):,} USD")
        print("\n".join(report(toss.holdings(seq), history, stop_pct)) or "보유 종목 없음")


def plan(budget: Decimal | None) -> None:
    toss, accounts = connect()
    history = _public_json("web/public/data/detection_history.json")
    config = _public_json("config.json")
    warn_if_stale(_public_json("web/public/data/meta.json")["updated_at"], datetime.now(timezone.utc))
    for acc in accounts:
        show_plan(toss, acc, history, config, budget)


def _positive(text: str) -> Decimal:
    try:
        value = Decimal(text.replace(",", ""))
    except ArithmeticError:
        value = Decimal(0)
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError("0보다 큰 금액이어야 합니다")
    return value


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="토스증권 조회와 주문안 (주문 전송 없음)")
    parser.add_argument("command", nargs="?", choices=["show", "setup", "plan"], default="show")
    parser.add_argument("--budget", type=_positive, help="plan: 전략에 쓸 총액(USD). 생략하면 계좌 전체")
    args = parser.parse_args()
    try:
        if args.command == "setup":
            setup()
        elif args.command == "plan":
            plan(args.budget)
        else:
            show()
    except TossError as e:
        sys.exit(str(e))
    except requests.RequestException as e:
        where = "스크리너 데이터" if "githubusercontent" in str(getattr(e.request, "url", "")) else "토스증권"
        sys.exit(f"{where} 서버에 연결하지 못했습니다: {type(e).__name__}")


if __name__ == "__main__":
    main()
