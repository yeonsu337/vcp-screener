"""토스증권 Open API 조회 도구 (읽기 전용).

    py scripts/toss.py setup    키 저장 (최초 1회)
    py scripts/toss.py          잔고, 보유 종목, 스크리너 상태 비교

주문 기능은 없다. 토큰 발급을 빼면 READ_PATHS의 GET 요청만 보낸다.
이 저장소는 공개이므로 키와 토큰은 저장소 밖(~/.toss)에 두고, 계좌 정보는
화면에만 출력한다. 토스는 등록된 IP만 허용하므로 GitHub Actions나 Vercel이 아닌
본인 PC에서 실행한다.

문서: https://openapi.tossinvest.com/openapi-docs/overview.md
"""
from __future__ import annotations

import getpass
import json
import os
import sys
import time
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
}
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


def _public_json(path: str) -> dict:
    res = requests.get(f"{SCREENER}/{path}", timeout=15)
    res.raise_for_status()
    return res.json()


def screener_status(item: dict, history: dict) -> str:
    symbol = item["symbol"].upper()
    keys = [f"{symbol}.KS", f"{symbol}.KQ"] if item["marketCountry"] == "KR" else [symbol, symbol.replace(".", "-")]
    entry = next((history[k] for k in keys if k in history), None)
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


def setup() -> None:
    print("토스증권 PC 웹 설정 > Open API에서 발급한 값을 붙여넣으세요. 화면에는 표시되지 않습니다.")
    client_id = getpass.getpass("client_id: ").strip()
    secret = getpass.getpass("client_secret: ").strip()
    if not client_id or not secret:
        sys.exit("값이 비어 있어 저장하지 않았습니다.")
    _write_private(HOME / "credentials.json", {"client_id": client_id, "client_secret": secret})
    print(f"저장했습니다: {HOME / 'credentials.json'}")


def show() -> None:
    cred = _read(HOME / "credentials.json")
    if not cred:
        sys.exit("저장된 키가 없습니다. 먼저 setup을 실행하세요.")
    toss = TossReader(cred["client_id"], cred["client_secret"])
    history = _public_json("web/public/data/detection_history.json")
    stop_pct = _public_json("config.json")["stop_loss_pct"]
    accounts = toss.accounts()
    if not accounts:
        sys.exit("연결은 됐지만 조회할 수 있는 종합 계좌가 없습니다.")
    for acc in accounts:
        seq = acc["accountSeq"]
        print(f"\n계좌 ****{acc['accountNo'][-4:]} 연결 성공")
        print(f"매수 가능 현금: {toss.cash(seq, 'KRW'):,} KRW / {toss.cash(seq, 'USD'):,} USD")
        print("\n".join(report(toss.holdings(seq), history, stop_pct)) or "보유 종목 없음")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    command = sys.argv[1] if len(sys.argv) > 1 else "show"
    if command not in ("setup", "show"):
        sys.exit("사용법: py scripts/toss.py [setup|show]")
    try:
        setup() if command == "setup" else show()
    except TossError as e:
        sys.exit(str(e))
    except requests.RequestException as e:
        sys.exit(f"{'스크리너 데이터' if 'githubusercontent' in str(getattr(e.request, 'url', '')) else '토스증권'} 서버에 연결하지 못했습니다: {type(e).__name__}")


if __name__ == "__main__":
    main()
