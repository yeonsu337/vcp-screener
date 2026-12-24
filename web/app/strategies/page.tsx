import fs from "fs";
import path from "path";
import type { Metadata } from "next";
import Link from "next/link";
import StrategyView, { type StrategyData } from "./StrategyView";

export const dynamic = "force-static";
export const metadata: Metadata = { title: "전략별 백테스트 | VCP Screener" };

function load(): StrategyData | null {
  const p = path.join(process.cwd(), "public", "data", "strategy_backtest.json");
  return fs.existsSync(p) ? JSON.parse(fs.readFileSync(p, "utf-8")) : null;
}

export default function StrategiesPage() {
  const data = load();
  return (
    <main className="max-w-6xl mx-auto px-4 py-6 md:py-10">
      <nav className="mb-4 flex items-center gap-3 text-sm">
        <Link href="/" className="text-muted hover:text-accent">
          &larr; Home
        </Link>
        <span className="text-border">/</span>
        <Link href="/backtest" className="text-muted hover:text-accent">
          스크리너 매매 기록
        </Link>
      </nav>
      <h1 className="text-2xl md:text-3xl font-bold tracking-tight">전략별 백테스트</h1>
      {data ? (
        <StrategyView data={data} />
      ) : (
        <p className="text-muted mt-4">백테스트 결과 파일이 아직 없습니다.</p>
      )}
    </main>
  );
}
