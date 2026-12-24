"""알림. 항상 화면과 로그에 남기고, ~/.toss/telegram.json이 있으면 텔레그램으로도 보낸다."""
from __future__ import annotations

import logging

import requests

from trader.feed import toss

log = logging.getLogger("trader")


def send(text: str) -> None:
    log.info(text)
    cred = toss._read(toss.HOME / "telegram.json")
    if not cred:
        return
    try:
        res = requests.post(f"https://api.telegram.org/bot{cred['token']}/sendMessage", timeout=10,
                            json={"chat_id": cred["chat_id"], "text": text})
        if res.status_code != 200:
            log.warning("텔레그램 전송 실패: HTTP %s", res.status_code)
    except requests.RequestException as e:   # 예외 문구에는 봇 토큰이 든 주소가 들어 있어 종류만 남긴다
        log.warning("텔레그램 전송 실패: %s", type(e).__name__)
