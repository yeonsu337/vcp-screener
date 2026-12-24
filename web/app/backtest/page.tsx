import fs from "fs";
import path from "path";
import Link from "next/link";
import BacktestTable, { type BacktestRow } from "./BacktestTable";

export const dynamic = "force-static";
export const revalidate = 3600;

type HistoryEntry = {
  first_detected: string;
  detection_price: number | null;
  detection_score: number | null;
  market: string;
  company: string;
  last_seen: string;
  current_price: number | null;
  current_score: number | null;
  rs_rating: number | null;
  exited?: boolean;
  exit_date?: string;
  exit_price?: number;
  exit_reasons?: string[];
  // Peak / profit-signal tracking (display only — no auto-exit)
  max_return_pct?: number;
  peak_price?: number;
  return_pct?: number;
  profit_signal_partial?: boolean;
  profit_signal_full?: boolean;
  strategy?: string; // set on entries made under the current rules
  past_trades?: HistoryEntry[]; // earlier closed trades in the same ticker
};

function loadHistory(): Record<string, HistoryEntry> {
  const p = path.join(process.cwd(), "public", "data", "detection_history.json");
  if (!fs.existsSync(p)) return {};
  try {
    return JSON.parse(fs.readFileSync(p, "utf-8"));
  } catch {
    return {};
  }
}

function daysBetween(a: string, b: string): number {
  return Math.floor(
    (new Date(b).getTime() - new Date(a).getTime()) / (1000 * 60 * 60 * 24),
  );
}

export default function BacktestPage() {
  const history = loadHistory();
  const today = new Date().toISOString().slice(0, 10);

  const rows: BacktestRow[] = [];
  const trades = Object.entries(history).flatMap(([ticker, h]) =>
    [...(h.past_trades ?? []), h].map((t) => [ticker, t] as const),
  );
  for (const [ticker, h] of trades) {
    if (!h.detection_price || !h.current_price) continue;
    // A closed trade stops at its exit: neither its days nor its return move on.
    const closed = h.exited && h.exit_price != null;
    const days = daysBetween(h.first_detected, (closed && h.exit_date) || today);
    const lastPrice = closed ? h.exit_price! : h.current_price;
    const ret = ((lastPrice - h.detection_price) / h.detection_price) * 100;
    const lastSeenDays = daysBetween(h.last_seen, today);
    rows.push({
      ticker,
      company: h.company || "",
      market: h.market || "US",
      first_detected: h.first_detected,
      days_tracked: days,
      detection_price: h.detection_price,
      current_price: h.current_price,
      return_pct: ret,
      detection_score: h.detection_score ?? 0,
      current_score: h.current_score ?? null,
      still_active: lastSeenDays <= 1,
      new_rules: h.strategy === "growth_hold",
      exited: h.exited ?? false,
      exit_date: h.exit_date,
      exit_price: h.exit_price,
      exit_reasons: h.exit_reasons,
      max_return_pct: h.max_return_pct,
      peak_price: h.peak_price,
      profit_signal_partial: h.profit_signal_partial,
      profit_signal_full: h.profit_signal_full,
    });
  }

  return (
    <main className="max-w-6xl mx-auto px-4 py-6 md:py-10">
      <nav className="mb-4 flex items-center gap-3 text-sm">
        <Link href="/" className="text-muted hover:text-accent">
          &larr; Home
        </Link>
        <span className="text-border">/</span>
        <Link href="/tracking" className="text-muted hover:text-accent">
          My Tracking
        </Link>
        <span className="text-border">/</span>
        <Link href="/strategies" className="text-accent hover:underline">
          전략별 백테스트
        </Link>
      </nav>

      <header className="mb-6">
        <h1 className="text-2xl md:text-3xl font-bold tracking-tight">
          Backtest &mdash; Screener Performance
        </h1>
        <p className="text-muted text-sm mt-1">
          Tracks return since first VCP detection. Prices refresh every 30s during market hours.
        </p>
        <details className="mt-3 text-xs">
          <summary className="cursor-pointer text-muted hover:text-accent">
            매수·매도 규칙
          </summary>
          <div className="mt-2 p-3 bg-border/20 rounded text-text/80 leading-relaxed">
            {/* 수치는 저장소의 config.json과 같아야 합니다 */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
              <div className="md:col-span-2">
                <span className="font-semibold">매수</span> 상승 추세(Stage 2, RS ≥ 70) 목록에 새로 들어온 종목 중 이익 +25%, 매출 +15% 이상 성장. 최대 20종목, 업종당 5종목, 바이오 제외
              </div>
              <div>
                <span className="text-red-300 font-mono text-[10px] px-1 py-0.5 rounded bg-red-500/20 border border-red-500/40 mr-1">EX2</span>
                진입가 대비 −30% 비상 손절
              </div>
              <div>
                <span className="text-amber-300 font-mono text-[10px] px-1 py-0.5 rounded bg-amber-500/20 border border-amber-500/40 mr-1">EX9</span>
                3개월 시점에 현지 지수보다 10%p 넘게 뒤처지면 매도 (1회)
              </div>
              <div>
                <span className="text-sky-300 font-mono text-[10px] px-1 py-0.5 rounded bg-sky-500/20 border border-sky-500/40 mr-1">EX8</span>
                6개월마다 점검: 추세가 꺾이거나 실적 성장이 기준에 못 미치면 매도
              </div>
              <div className="md:col-span-2 mt-1 text-[11px] text-muted/80">
                2026-12-24 이전 거래는 옛 규칙(EX1~EX7)으로 매매한 기록입니다.
              </div>
            </div>
          </div>
        </details>
      </header>

      <BacktestTable rows={rows} />

      <footer className="mt-10 pt-6 border-t border-border text-xs text-muted">
        Open positions are priced live (last close when markets are shut).
        Closed trades use their exit price. Not investment advice. Past
        detection does not guarantee future performance.
      </footer>
    </main>
  );
}
