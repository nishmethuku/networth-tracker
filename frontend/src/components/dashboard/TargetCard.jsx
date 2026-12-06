import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import Card from "../Card";
import { fetchExchangeRates } from "../../api";
import { MONTHLY_RATE, TARGET_AMOUNT_INR, targetFor, targetRows } from "../../utils/targetPath";
import { formatCurrencyCompact, formatPercent, todayISO } from "../../utils/formatters";

function monthLabel(month) {
  return new Date(`${month}-01T00:00:00`).toLocaleString("en-US", { month: "short", year: "numeric" });
}

function prevMonth(iso) {
  const d = new Date(`${iso.slice(0, 7)}-01T00:00:00Z`);
  d.setUTCMonth(d.getUTCMonth() - 1);
  return d.toISOString().slice(0, 10);
}

function Stat({ label, value, note, color }) {
  return (
    <div style={{ background: "var(--bg-secondary)", borderRadius: "var(--radius)", padding: "0.75rem 1rem" }}>
      <div style={{ fontSize: "0.75rem", color: "var(--text-secondary)" }}>{label}</div>
      <div style={{ fontFamily: "var(--font-mono)", fontWeight: 700, color: color || "var(--text)" }}>{value}</div>
      {note && <div style={{ fontSize: "0.75rem", color: "var(--text-secondary)" }}>{note}</div>}
    </div>
  );
}

/** Net worth against a target path: 100 crore by 1 June 2030, worked backwards at 1.426% a month. */
export default function TargetCard({ history, current, currency }) {
  const [showMonths, setShowMonths] = useState(false);
  const { data: rates } = useQuery({
    queryKey: ["exchange-rates", "INR"],
    queryFn: () => fetchExchangeRates("INR"),
    staleTime: 1000 * 60 * 60,
  });
  const rate = currency === "INR" ? 1 : rates?.rates?.[currency];
  const goal = rate ? TARGET_AMOUNT_INR * rate : null;
  const today = todayISO();

  const view = useMemo(() => {
    if (!goal) return null;
    const target = targetFor(today, goal);
    const lastTarget = targetFor(prevMonth(today), goal);
    const estChange = target - lastTarget;
    const estPct = (estChange / lastTarget) * 100;
    // Real change: now against the latest saved snapshot from about a month ago or earlier.
    const cutoff = prevMonth(today).slice(0, 7);
    let base = null;
    for (const p of history || []) {
      if (p.date.slice(0, 7) <= cutoff && (!base || p.date > base.date)) base = p;
    }
    const realChange = base ? current - base.netWorth : null;
    const realPct = base && base.netWorth > 0 ? (realChange / base.netWorth) * 100 : null;
    return {
      target,
      deviation: current - target,
      deviationPct: ((current - target) / target) * 100,
      estChange,
      estPct,
      realChange,
      realPct,
    };
  }, [goal, today, current, history]);

  const rows = useMemo(() => (goal && showMonths ? targetRows(today.slice(0, 7), goal, history) : []), [goal, showMonths, today, history]);
  if (!view) return null;
  const ahead = view.deviation >= 0;
  const money = (v) => formatCurrencyCompact(v, currency);
  const signed = (v) => `${v >= 0 ? "+" : "−"}${money(Math.abs(v))}`;

  return (
    <Card
      title="How you are doing vs your target"
      subtitle={`${money(goal)} by 1 June 2030, worked backwards at ${(MONTHLY_RATE * 100).toFixed(3)}% a month`}
    >
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: "0.75rem", marginTop: "0.75rem" }}>
        <Stat label="Net worth now" value={money(current)} />
        <Stat label="Target for this month" value={money(view.target)} />
        <Stat
          label={ahead ? "Ahead of target" : "Behind target"}
          value={signed(view.deviation)}
          note={`${view.deviationPct >= 0 ? "+" : "−"}${Math.abs(view.deviationPct).toFixed(1)}% of target`}
          color={ahead ? "var(--success)" : "var(--danger)"}
        />
        <Stat label="Planned change this month" value={signed(view.estChange)} note={`${formatPercent(view.estPct, 3)} (estimated)`} />
        <Stat
          label="Real change over the last month"
          value={view.realChange == null ? "—" : signed(view.realChange)}
          note={view.realPct == null ? "Needs a saved snapshot from last month" : `${formatPercent(view.realPct, 3)} (real)`}
          color={view.realChange == null ? undefined : view.realChange >= view.estChange ? "var(--success)" : "var(--danger)"}
        />
      </div>
      <button
        type="button"
        aria-expanded={showMonths}
        onClick={() => setShowMonths((v) => !v)}
        style={{
          marginTop: "1rem",
          background: "transparent",
          border: "none",
          padding: 0,
          cursor: "pointer",
          color: "var(--text)",
          fontWeight: 600,
          fontSize: "0.875rem",
        }}
      >
        <span aria-hidden="true">{showMonths ? "▾ " : "▸ "}</span>
        Month by month
      </button>
      {showMonths && (
        <div style={{ overflowX: "auto", marginTop: "0.5rem", maxHeight: "22rem", overflowY: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.875rem" }}>
            <thead>
              <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border)" }}>
                <th style={{ padding: "0.4rem 0.6rem" }}>Month</th>
                <th style={{ padding: "0.4rem 0.6rem", textAlign: "right" }}>Target</th>
                <th style={{ padding: "0.4rem 0.6rem", textAlign: "right" }}>Actual</th>
                <th style={{ padding: "0.4rem 0.6rem", textAlign: "right" }}>Difference</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const diff = r.actual == null ? null : r.actual - r.target;
                return (
                  <tr key={r.month} style={{ borderBottom: "1px solid var(--border-light)" }}>
                    <td style={{ padding: "0.4rem 0.6rem" }}>{monthLabel(r.month)}</td>
                    <td style={{ padding: "0.4rem 0.6rem", textAlign: "right", fontFamily: "var(--font-mono)" }}>{money(r.target)}</td>
                    <td style={{ padding: "0.4rem 0.6rem", textAlign: "right", fontFamily: "var(--font-mono)" }}>
                      {r.actual == null ? "—" : money(r.actual)}
                    </td>
                    <td
                      style={{
                        padding: "0.4rem 0.6rem",
                        textAlign: "right",
                        fontFamily: "var(--font-mono)",
                        color: diff == null ? "var(--text-muted)" : diff >= 0 ? "var(--success)" : "var(--danger)",
                      }}
                    >
                      {diff == null ? "—" : signed(diff)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
