"""위험 관리. 에이전트의 제안을 거절하거나 수량을 정한다."""
from __future__ import annotations


def equity(sleeve: dict, prices: dict[str, float]) -> float:
    return sleeve["cash"] + sum(p["qty"] * prices.get(s, p["last"]) for s, p in sleeve["positions"].items())


def size(book: dict, name: str, cfg: dict, symbol: str, price: float, stop: float | None,
         prices: dict[str, float]) -> tuple[int, str]:
    """(정수 주식 수, 거절 사유). 수량이 있으면 사유는 빈 문자열이다."""
    sleeve = book["sleeves"][name]
    if book["halted"]:
        return 0, "비상 정지 상태"
    if not cfg["enabled"]:
        return 0, "꺼진 전략"
    # 실계좌는 종목별 잔고가 하나라, 두 전략이 같은 종목을 들면 손절과 수익을 나눌 수 없다.
    owner = next((n for n, s in book["sleeves"].items() if symbol in s["positions"]), None)
    if owner:
        return 0, f"{owner} 전략이 이미 보유"
    if len(sleeve["positions"]) >= cfg["max_positions"]:
        return 0, f"최대 {cfg['max_positions']}종목"
    total = equity(sleeve, prices)
    limit = cfg.get("daily_loss_limit")
    if limit and total <= sleeve.get("day_start_equity", total) * (1 - limit):
        return 0, f"하루 손실 한도 -{limit:.0%}"
    budget = min(total * cfg["max_weight"], sleeve["cash"] * 0.995)   # 수수료 몫을 남긴다
    if stop is not None and "risk_per_trade" in cfg:
        if stop >= price:
            return 0, "손절가가 매수가보다 높음"
        budget = min(budget, total * cfg["risk_per_trade"] / (price - stop) * price)
    qty = int(budget // price)
    return qty, "" if qty else f"배정 금액 {budget:,.0f} USD로 1주를 살 수 없음"
