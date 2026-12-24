export type StrategyInfo = { key: string; name: string; group: string; rule: string };

export const GROUPS = ["데이", "스윙", "장투", "하락장 후보", "기준"];

export const STRATEGIES: StrategyInfo[] = [
  { key: "day", name: "시초 돌파", group: "데이", rule: "미국 대형주 8개와 SPY, QQQ. 시초 5분이 양봉이고 거래량이 평소 이상이면 5분 고가 돌파에 매수, 5분 저가 손절, 당일 청산. 최대 3종목." },
  { key: "day3x", name: "나스닥 3배 양방향", group: "데이", rule: "QQQ 시초 5분 방향대로 돌파하면 3배 ETF(오르면 롱, 내리면 인버스)를 매수하고 당일 청산. QQQ 분봉에 3배를 곱해 계산했습니다." },
  { key: "swing", name: "VCP + 실적", group: "스윙", rule: "VCP 감지, 순이익 +25%·매출 +15%, RS 70 이상, SPY가 50·200일선 위일 때 매수. -8% 손절, 고점 -15% 또는 거래량을 동반한 50일선 이탈 시 매도. 최대 5종목." },
  { key: "bounce", name: "단기 급락 반등", group: "스윙", rule: "200일선 위 종목이 2일 RSI 10 아래로 급락하면 매수, 5일선 회복 또는 10일 뒤 매도. 최대 10종목." },
  { key: "hold", name: "추세 + 실적 성장", group: "장투", rule: "스크리너의 현재 규칙. 추세 목록에 새로 들어온 실적 성장주를 매수, 3개월·6개월 점검, -30% 손절. 최대 20종목, 업종당 5종목." },
  { key: "momentum", name: "자산 갈아타기", group: "하락장 후보", rule: "21거래일마다 SPY, 장기 국채(TLT), 금(GLD), 원자재(DBC), 달러(UUP), S&P 500 인버스(SH) 중 6개월 수익률 상위 2개를 절반씩 보유. 마이너스면 초단기 국채." },
  { key: "multi", name: "자산 분산 추세", group: "하락장 후보", rule: "SPY, 선진국 주식(EFA), 장기 국채(TLT), 금(GLD), 원자재(DBC)를 20%씩. 200일선 아래인 자산은 초단기 국채로 바꿈. 21거래일마다 점검." },
  { key: "inverse", name: "하락 추세 인버스", group: "하락장 후보", rule: "SPY가 50일선과 200일선 아래면 S&P 500 1배 인버스(SH), 아니면 초단기 국채." },
  { key: "hedged", name: "장투 절반 + 인버스 절반", group: "하락장 후보", rule: "장투 전략과 하락 추세 인버스 전략에 절반씩. 재조정 비용은 넣지 않았습니다." },
  { key: "cash", name: "200일선 대피", group: "하락장 후보", rule: "SPY가 200일선 위면 보유, 아래면 초단기 국채." },
  { key: "sector", name: "강한 섹터 3개", group: "하락장 후보", rule: "21거래일마다 11개 섹터 ETF 중 6개월 수익률 상위 3개 보유. 마이너스인 자리는 초단기 국채." },
  { key: "spy", name: "SPY 보유", group: "기준", rule: "S&P 500 ETF를 사서 그대로 보유." },
];
