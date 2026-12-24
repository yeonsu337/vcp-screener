"use client";

import { Fragment, useEffect, useRef, useState } from "react";
import { GROUPS, STRATEGIES } from "./strategies";

type Point = [string, number];
type Trade = { t: string; in: string; out: string; r: number };
type Strategy = {
  cagr: number;
  mdd: number;
  down_month_avg: number;
  down_month_win: number;
  down_months: number;
  last_month: number | null;
  windows: (number | null)[];
  from: string;
  to: string;
  curve: Point[];
  recent: Point[];
  n_trades?: number;
  win?: number;
  trades?: Trade[];
  open?: Trade[];
  robust?: { n: number } & Record<"cagr" | "mdd" | "down_month_avg" | "down_month_win", number[]>;
};
export type StrategyData = {
  as_of: string;
  start: string;
  month_ago: string;
  cost_pct: number;
  windows: { from: string; to: string; spy: number }[];
  strategies: Record<string, Strategy>;
};

const LINE = "#3987e5";
const BENCH = "#8b93a7";
const pct = (v: number | null | undefined, digits = 1) =>
  v == null ? "\u2014" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;
const tone = (v: number | null | undefined) =>
  v == null || Math.abs(v) < 0.05 ? "text-muted" : v > 0 ? "text-accent" : "text-danger";
const short = (d: string) => d.slice(2).replaceAll("-", ".");

/** from 이후를 잘라 시작을 0%로 맞춘다. */
function rebase(points: Point[], from: string): Point[] {
  const cut = points.filter(([d]) => d >= from);
  return cut.map(([d, v]) => [d, (v / cut[0][1] - 1) * 100]);
}

function Chart({ name, main, bench }: { name: string; main: Point[]; bench: Point[] }) {
  const svg = useRef<SVGSVGElement>(null);
  const [at, setAt] = useState<number | null>(null);
  const [W, setW] = useState(720);
  useEffect(() => {
    // 좁은 화면에서 축 글자가 함께 줄지 않도록 실제 너비로 그린다.
    const seen = new ResizeObserver(([e]) => setW(Math.max(280, Math.round(e.contentRect.width))));
    seen.observe(svg.current!);
    return () => seen.disconnect();
  }, []);
  const H = 260, L = 48, R = 12, T = 12, B = 26;
  const benchAt = new Map(bench);
  const values = [...main, ...bench].map((p) => p[1]).concat(0);
  const lo = Math.min(...values), hi = Math.max(...values), pad = (hi - lo || 1) * 0.06;
  const x = (i: number) => L + (i / Math.max(main.length - 1, 1)) * (W - L - R);
  const y = (v: number) => T + ((hi + pad - v) / (hi - lo + 2 * pad)) * (H - T - B);
  const raw = (hi - lo || 1) / 6, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((k) => k * mag).find((s) => s >= raw)!;
  const ticks: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) ticks.push(v);
  const line = (get: (p: Point) => number | undefined) =>
    main.map((p, i) => [i, get(p)] as const).filter((q) => q[1] != null)
      .map(([i, v], k) => `${k ? "L" : "M"}${x(i).toFixed(1)},${y(v!).toFixed(1)}`).join("");
  const move = (e: React.PointerEvent) => {
    const box = svg.current!.getBoundingClientRect();
    const i = Math.round((((e.clientX - box.left) / box.width) * W - L) / (W - L - R) * (main.length - 1));
    setAt(Math.max(0, Math.min(main.length - 1, i)));
  };
  const i = at ?? main.length - 1;
  return (
    <div>
      <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm mb-2">
        <span className="num text-muted">{main[i][0]}</span>
        <span><i className="inline-block w-4 h-0.5 align-middle mr-2" style={{ background: LINE }} />{name} <b className="num">{pct(main[i][1])}</b></span>
        {bench !== main && (
          <span><i className="inline-block w-4 h-0.5 align-middle mr-2" style={{ background: BENCH }} />SPY <b className="num">{pct(benchAt.get(main[i][0]))}</b></span>
        )}
      </div>
      <svg ref={svg} viewBox={`0 0 ${W} ${H}`} className="w-full h-[260px] touch-pan-y" role="img"
        aria-label={`${name}와 SPY의 누적 수익률`} onPointerMove={move} onPointerLeave={() => setAt(null)}>
        {ticks.map((v) => (
          <g key={v}>
            <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke={Math.abs(v) < 1e-9 ? "#3a4256" : "#1f2430"} />
            <text x={L - 6} y={y(v) + 4} textAnchor="end" fontSize="12" fill={BENCH}>{Number(v.toFixed(1))}%</text>
          </g>
        ))}
        <text x={L} y={H - 6} fontSize="12" fill={BENCH}>{main[0][0]}</text>
        <text x={W - R} y={H - 6} fontSize="12" fill={BENCH} textAnchor="end">{main[main.length - 1][0]}</text>
        {bench !== main && <path d={line((p) => benchAt.get(p[0]))} fill="none" stroke={BENCH} strokeWidth="1.5" strokeDasharray="5 4" />}
        <path d={line((p) => p[1])} fill="none" stroke={LINE} strokeWidth="2" />
        {at != null && <line x1={x(i)} x2={x(i)} y1={T} y2={H - B} stroke={BENCH} strokeDasharray="3 3" />}
        <circle cx={x(i)} cy={y(main[i][1])} r="4" fill={LINE} stroke="#141821" strokeWidth="2" />
      </svg>
    </div>
  );
}

function Trades({ title, rows, open }: { title: string; rows: Trade[]; open?: boolean }) {
  return (
    <div>
      <h3 className="font-semibold mb-2">{title}</h3>
      {rows.length === 0 && <p className="text-sm text-muted">없음</p>}
      <table className="w-full text-sm">
        <tbody>
          {rows.map((t) => (
            <tr key={t.t + t.in} className="border-t border-border">
              <td className="py-1.5 font-medium">{t.t}</td>
              <td className="num text-muted text-xs">{short(t.in)}{open ? " 매수" : ` ~ ${short(t.out)}`}</td>
              <td className={`num text-right ${tone(t.r)}`}>{pct(t.r)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function StrategyView({ data }: { data: StrategyData }) {
  const [key, setKey] = useState("momentum");
  const [range, setRange] = useState<"month" | "quarter" | "all">("month");
  const all = STRATEGIES.filter((s) => data.strategies[s.key]);
  const info = all.find((s) => s.key === key) ?? all[0];
  const s = data.strategies[info.key];
  const spy = data.strategies.spy;
  const latest = data.windows.length - 1;
  const w = data.windows[latest];

  // 분봉으로 계산한 데이 전략은 매일 갱신되지 않아 끝나는 날이 다를 수 있다.
  const from = range === "month" ? data.month_ago : range === "quarter" ? s.recent[0][0] : s.curve[0][0];
  const source = range === "all" ? "curve" : "recent";
  const main = rebase(s[source], from);
  const bench = info.key === "spy" ? main : rebase(spy[source], main[0]?.[0] ?? from);

  return (
    <>
      <p className="text-muted text-sm mt-1">
        {data.start} ~ {data.as_of}, 편도 비용 {data.cost_pct.toFixed(2)}% 반영. 과거 시뮬레이션이며 실제 매매 기록이 아닙니다.
      </p>
      <p className="mt-4 text-sm leading-relaxed max-w-3xl">
        최근 한 달({data.month_ago} 이후) SPY는 <b className="num">{pct(spy.last_month)}</b>, 가장 최근의 큰 하락 구간({w.from} ~ {w.to})에는{" "}
        <b className="num">{pct(w.spy)}</b>였습니다. 한 달 결과는 우연에 크게 좌우되므로, SPY가 하락한 {spy.down_months}개월 전체의 평균을 함께 보세요.
      </p>

      <div className="card mt-5 overflow-x-auto">
        <table className="w-full text-sm whitespace-nowrap">
          <thead className="text-xs text-muted">
            <tr>
              <th className="text-left font-medium px-3 py-2 sticky left-0 bg-panel">전략</th>
              <th className="text-right font-medium px-3">최근 1개월</th>
              <th className="text-right font-medium px-3">최근 하락 구간</th>
              <th className="text-right font-medium px-3">하락한 달 평균</th>
              <th className="text-right font-medium px-3">하락한 달에 번 비율</th>
              <th className="text-right font-medium px-3">연수익률</th>
              <th className="text-right font-medium px-3">최대 낙폭</th>
            </tr>
          </thead>
          <tbody>
            {GROUPS.map((g) => (
              <Fragment key={g}>
                <tr className="border-t border-border bg-border/20">
                  <th colSpan={7} className="text-left text-xs text-muted font-medium px-3 py-1.5">{g}</th>
                </tr>
                {all.filter((x) => x.group === g).map((x) => {
                  const r = data.strategies[x.key];
                  return (
                    <tr key={x.key} onClick={() => setKey(x.key)}
                      className={`border-t border-border cursor-pointer hover:bg-border/30 ${x.key === info.key ? "bg-border/40" : ""}`}>
                      <td className="px-3 py-2.5 sticky left-0 bg-panel">
                        <button aria-pressed={x.key === info.key} className={x.key === info.key ? "font-semibold underline underline-offset-4" : ""}>{x.name}</button>
                        {r.from > data.start && <span className="block text-[11px] text-muted">{r.from.slice(0, 7)}부터</span>}
                      </td>
                      {[r.last_month, r.windows[latest], r.down_month_avg].map((v, k) => (
                        <td key={k} className={`num text-right px-3 ${tone(v)}`}>{pct(v)}</td>
                      ))}
                      <td className="num text-right px-3">{r.down_month_win}%</td>
                      <td className={`num text-right px-3 ${tone(r.cagr)}`}>{pct(r.cagr)}</td>
                      <td className="num text-right px-3">{pct(r.mdd)}</td>
                    </tr>
                  );
                })}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>

      <section className="card mt-5 p-4 md:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="max-w-2xl">
            <h2 className="text-lg font-semibold">{info.group}: {info.name}</h2>
            <p className="text-sm text-muted mt-1 leading-relaxed">{info.rule}</p>
          </div>
          <div className="flex rounded border border-border text-sm" role="group" aria-label="기간">
            {([["month", "1개월"], ["quarter", "3개월"], ["all", "전체"]] as const).map(([k, label]) => (
              <button key={k} aria-pressed={range === k} onClick={() => setRange(k)}
                className={`px-3 py-2 ${range === k ? "bg-border text-text" : "text-muted"}`}>{label}</button>
            ))}
          </div>
        </div>
        <div className="mt-4">
          {main.length > 1 ? <Chart key={info.key + range} name={info.name} main={main} bench={bench} /> : <p className="text-sm text-muted">이 기간의 데이터가 없습니다.</p>}
          {s.to < data.as_of && <p className="text-xs text-muted mt-1">이 전략은 분봉이 필요해 {s.to}까지만 계산되어 있습니다.</p>}
        </div>

        <div className="grid md:grid-cols-2 gap-6 mt-6">
          <div>
            <h3 className="font-semibold mb-2">SPY가 9% 넘게 내린 구간</h3>
            <table className="w-full text-sm">
              <thead className="text-xs text-muted">
                <tr><th className="text-left font-medium pb-1">구간</th><th className="text-right font-medium">SPY</th><th className="text-right font-medium">{info.name}</th></tr>
              </thead>
              <tbody>
                {data.windows.map((x, k) => (
                  <tr key={x.from} className="border-t border-border">
                    <td className="num py-1.5 text-xs">{short(x.from)} ~ {short(x.to)}</td>
                    <td className="num text-right">{pct(x.spy)}</td>
                    <td className={`num text-right ${tone(s.windows[k])}`}>{pct(s.windows[k])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="text-sm">
            {s.n_trades != null && <p className="mb-3">거래 <b className="num">{s.n_trades.toLocaleString()}</b>건, 적중률 <b className="num">{s.win}%</b></p>}
            {s.robust && (
              <>
                <h3 className="font-semibold mb-2">조건을 바꿔도 유지되나</h3>
                <p className="text-muted mb-2">관찰 기간과 점검일을 바꾼 {s.robust.n}가지 결과의 최저, 중간, 최고입니다.</p>
                <table className="w-full">
                  <tbody>
                    {([["cagr", "연수익률"], ["mdd", "최대 낙폭"], ["down_month_avg", "하락한 달 평균"]] as const).map(([f, label]) => (
                      <tr key={f} className="border-t border-border">
                        <td className="py-1.5">{label}</td>
                        {s.robust![f].map((v, k) => <td key={k} className="num text-right">{pct(v)}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </div>
          {s.open && <Trades title="지금 보유 중 (시뮬레이션)" rows={s.open} open />}
          {s.trades && <Trades title="최근 청산 15건" rows={s.trades} />}
        </div>
      </section>

      <footer className="mt-8 pt-5 border-t border-border text-xs text-muted leading-relaxed">
        종목 전략은 그날의 S&P 500·나스닥 100 구성 종목만 매매했습니다. 상장폐지된 일부 종목은 데이터가 없어 결과가 실제보다 좋게 나올 수 있습니다.
        세금과 환전 비용은 넣지 않았습니다. 여러 규칙을 비교한 결과라 앞으로의 성과는 더 낮을 수 있습니다. 투자 권유가 아닙니다.
      </footer>
    </>
  );
}
