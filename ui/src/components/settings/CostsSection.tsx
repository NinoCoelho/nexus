/**
 * Cost dashboard for Settings → Models.
 *
 * Reads the /costs/* surface (CostTracker tables in the sessions DB):
 * totals, daily/monthly trend, per-bot breakdown and the most expensive
 * sessions. Self-contained — fetches its own data and bot names, so
 * ModelsTab only needs to render it.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertCircle, RefreshCw } from "lucide-react";
import SettingsSection from "./SettingsSection";
import { useToast } from "../../toast/ToastProvider";
import { getBots } from "../../api/bots";
import {
  getBotsCost,
  getDailyCost,
  getMonthlyCost,
  getTopSessionsCost,
  getTotalCost,
  type BotCost,
  type CostPeriod,
  type SessionCost,
} from "../../api/costs";
import "./CostsSection.css";

type ChartMode = "day" | "month";

const DAILY_DAYS = 14;
const MONTHLY_MONTHS = 12;
const TOP_SESSIONS = 10;

/** $ with 4 decimals while values are tiny (per-token costs), 2 once it's real money. */
function fmtMoney(v: number): string {
  if (v > 0 && v < 1) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
}

/** 50.2M / 420.1k / 931 compact token counts. */
function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

/** Local "YYYY-MM-DD" — close enough to the tracker's UTC periods for display. */
function todayKey(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** allSettled semantics as a value: null means "this query failed". */
async function safe<T>(p: Promise<T>): Promise<T | null> {
  try {
    return await p;
  } catch {
    return null;
  }
}

/** "—" when tokens moved but nothing was charged (model without pricing). */
function spendCell(totalCost: number, tokens: number): string {
  if (totalCost > 0) return fmtMoney(totalCost);
  return tokens > 0 ? "—" : "$0.00";
}

export default function CostsSection() {
  const toast = useToast();
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [chartMode, setChartMode] = useState<ChartMode>("day");

  const [total, setTotal] = useState<number | null>(null);
  const [daily, setDaily] = useState<CostPeriod[] | null>(null);
  const [monthly, setMonthly] = useState<CostPeriod[] | null>(null);
  const [bots, setBots] = useState<BotCost[] | null>(null);
  const [topSessions, setTopSessions] = useState<SessionCost[] | null>(null);
  const [botNames, setBotNames] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    const [t, d, m, b, s, names] = await Promise.all([
      safe(getTotalCost()),
      safe(getDailyCost(DAILY_DAYS)),
      safe(getMonthlyCost(MONTHLY_MONTHS)),
      safe(getBotsCost()),
      safe(getTopSessionsCost(TOP_SESSIONS)),
      safe(getBots()),
    ]);
    setTotal(t === null ? null : t.total_cost);
    setDaily(d === null ? null : d.periods);
    setMonthly(m === null ? null : m.periods);
    setBots(b === null ? null : b.bots);
    setTopSessions(s === null ? null : s.sessions);
    if (names) {
      const map: Record<string, string> = {};
      for (const bot of names) map[bot.id] = bot.name;
      setBotNames(map);
    } else {
      setBotNames({});
    }
    const failed = [t, d, m, b, s].filter((x) => x === null).length;
    if (failed > 0) toast.error(`Cost data: ${failed} of 5 queries failed`);
  }, [toast]);

  useEffect(() => {
    load().finally(() => setLoading(false));
  }, [load]);

  const handleRefresh = useCallback(async () => {
    setRefreshing(true);
    try {
      await load();
    } finally {
      setRefreshing(false);
    }
  }, [load]);

  const periods: CostPeriod[] =
    chartMode === "day" ? daily ?? [] : monthly ?? [];
  const maxCost = useMemo(
    () => Math.max(...periods.map((p) => p.total_cost), 0),
    [periods],
  );

  const today = useMemo(() => {
    const key = todayKey();
    return daily?.find((p) => p.period === key) ?? null;
  }, [daily]);

  const thisMonth = useMemo(() => {
    const key = todayKey().slice(0, 7);
    return monthly?.find((p) => p.period === key) ?? null;
  }, [monthly]);

  const botRows = useMemo(
    () => [...(bots ?? [])].sort((a, b) => b.total_cost - a.total_cost),
    [bots],
  );

  /** Aggregate honesty flag: tokens moved but nothing charged → some model lacked pricing. */
  const unpriced = useMemo(() => {
    const moved = (rows: { total_cost: number; input_tokens: number; output_tokens: number }[]) =>
      rows.some((r) => r.input_tokens + r.output_tokens > 0 && r.total_cost === 0);
    return moved(bots ?? []) || moved(topSessions ?? []);
  }, [bots, topSessions]);

  if (loading) {
    return (
      <SettingsSection title="Costs" icon="💰">
        <div className="loading-state">Loading...</div>
      </SettingsSection>
    );
  }

  return (
    <SettingsSection
      title="Costs"
      icon="💰"
      help={{
        title: "Token usage & spend",
        body: (
          <>
            Token usage recorded per turn, with dollar estimates for models that have pricing
            data. Models without known pricing still show their token counts — those rows show
            a dash instead of a misleading $0.00.
          </>
        ),
      }}
    >
      <div className="costs-section">
        {unpriced && (
          <div className="costs-note">
            <AlertCircle size={14} />
            <span>
              No pricing data for some models — their rows show “—” for dollars; token counts
              are still accurate.
            </span>
          </div>
        )}

        {/* Summary cards */}
        <div className="costs-summary">
          <div className="costs-card costs-card--total">
            <span className="costs-card__label">All time</span>
            <span className="costs-card__value">
              {total !== null ? fmtMoney(total) : "—"}
            </span>
            <span className="costs-card__sub">total recorded spend</span>
          </div>
          <div className="costs-card">
            <span className="costs-card__label">Today</span>
            <span className="costs-card__value">
              {today ? fmtMoney(today.total_cost) : "$0.00"}
            </span>
            <span className="costs-card__sub">
              {today
                ? `${fmtTokens(today.input_tokens)} in · ${fmtTokens(today.output_tokens)} out`
                : "no activity"}
            </span>
          </div>
          <div className="costs-card">
            <span className="costs-card__label">This month</span>
            <span className="costs-card__value">
              {thisMonth ? fmtMoney(thisMonth.total_cost) : "$0.00"}
            </span>
            <span className="costs-card__sub">
              {thisMonth
                ? `${fmtTokens(thisMonth.input_tokens)} in · ${fmtTokens(thisMonth.output_tokens)} out`
                : "no activity"}
            </span>
          </div>
        </div>

        {/* Trend chart */}
        {(daily !== null || monthly !== null) && (
          <div className="costs-chart-block">
            <div className="costs-chart-header">
              <h3>Trend</h3>
              <div className="costs-chart-toggle">
                <button
                  type="button"
                  className={chartMode === "day" ? "active" : ""}
                  onClick={() => setChartMode("day")}
                >
                  Day
                </button>
                <button
                  type="button"
                  className={chartMode === "month" ? "active" : ""}
                  onClick={() => setChartMode("month")}
                >
                  Month
                </button>
              </div>
            </div>
            {periods.length === 0 ? (
              <div className="costs-empty">No recorded activity yet.</div>
            ) : (
              <div className="costs-chart">
                {periods.map((p) => (
                  <div
                    key={p.period}
                    className="costs-chart__bar-wrap"
                    title={`${p.period} — ${fmtMoney(p.total_cost)} · ${p.session_count} turns · ${fmtTokens(p.input_tokens)} in / ${fmtTokens(p.output_tokens)} out`}
                  >
                    <div
                      className={`costs-chart__bar ${p.total_cost > 0 ? "" : "costs-chart__bar--zero"}`}
                      style={{
                        height:
                          maxCost > 0 && p.total_cost > 0
                            ? `${Math.max(4, Math.round((p.total_cost / maxCost) * 100))}%`
                            : "2px",
                      }}
                    />
                    <span className="costs-chart__label">
                      {chartMode === "day" ? p.period.slice(5) : p.period.slice(2)}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Per-bot breakdown */}
        {bots !== null && (
          <div className="costs-table-block">
            <h3>By bot</h3>
            {botRows.length === 0 ? (
              <div className="costs-empty">No recorded usage yet.</div>
            ) : (
              <table className="creds-table costs-table">
                <thead>
                  <tr>
                    <th>Bot</th>
                    <th className="costs-num">Spend</th>
                    <th className="costs-num">Turns</th>
                    <th className="costs-num">Tokens in</th>
                    <th className="costs-num">Tokens out</th>
                  </tr>
                </thead>
                <tbody>
                  {botRows.map((b) => (
                    <tr key={b.project_id}>
                      <td>{botNames[b.project_id] ?? b.project_id}</td>
                      <td className="costs-num">{spendCell(b.total_cost, b.input_tokens + b.output_tokens)}</td>
                      <td className="costs-num">{b.session_count}</td>
                      <td className="costs-num">{fmtTokens(b.input_tokens)}</td>
                      <td className="costs-num">{fmtTokens(b.output_tokens)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}

        {/* Most expensive sessions */}
        {topSessions !== null && topSessions.length > 0 && (
          <div className="costs-table-block">
            <h3>Top sessions</h3>
            <table className="creds-table costs-table">
              <thead>
                <tr>
                  <th>Session</th>
                  <th>Model</th>
                  <th className="costs-num">Spend</th>
                  <th className="costs-num">Tokens in</th>
                  <th className="costs-num">Tokens out</th>
                </tr>
              </thead>
              <tbody>
                {topSessions.map((s) => (
                  <tr key={s.session_id}>
                    <td className="costs-session" title={s.session_id}>
                      {s.session_id.slice(0, 8)}…
                    </td>
                    <td>{s.model || "—"}</td>
                    <td className="costs-num">
                      {spendCell(s.total_cost, s.input_tokens + s.output_tokens)}
                    </td>
                    <td className="costs-num">{fmtTokens(s.input_tokens)}</td>
                    <td className="costs-num">{fmtTokens(s.output_tokens)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <div className="costs-footer">
          <button
            type="button"
            className="costs-refresh-btn"
            onClick={handleRefresh}
            disabled={refreshing}
          >
            <RefreshCw size={14} className={refreshing ? "spin" : ""} />
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
        </div>
      </div>
    </SettingsSection>
  );
}
