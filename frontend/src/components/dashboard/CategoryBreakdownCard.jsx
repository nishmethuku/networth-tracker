import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import Card from "../Card";
import { fetchBudgetEntries } from "../../api";
import { categoryTotals, periodStart } from "../../utils/categoryTotals";
import { getBudgetCategoryLabel } from "../../constants/enums";
import { formatCurrencyForDisplay, todayISO } from "../../utils/formatters";

const PERIODS = [
  { value: "month", label: "Monthly", noun: "this month" },
  { value: "quarter", label: "Quarterly", noun: "this quarter" },
  { value: "year", label: "Yearly", noun: "this year" },
];
const TYPES = [
  { value: "expense", label: "Expenses" },
  { value: "income", label: "Income" },
];

function Choice({ options, value, onChange, label }) {
  return (
    <div
      role="group"
      aria-label={label}
      style={{ display: "inline-flex", border: "1px solid var(--border)", borderRadius: "var(--radius)", overflow: "hidden" }}
    >
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          aria-pressed={value === o.value}
          onClick={() => onChange(o.value)}
          style={{
            padding: "0.35rem 0.75rem",
            fontSize: "0.8125rem",
            border: "none",
            borderRadius: 0,
            cursor: "pointer",
            background: value === o.value ? "var(--text)" : "var(--card)",
            color: value === o.value ? "var(--text-inverse)" : "var(--text)",
          }}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** Expenses or income by category for this month, quarter or year, chosen with two switches. */
export default function CategoryBreakdownCard({ currency, householdId }) {
  const [type, setType] = useState("expense");
  const [period, setPeriod] = useState("month");
  const today = todayISO();
  // Always fetch from the start of the year so switching between month, quarter and year needs no new request.
  const since = periodStart(today, "year");
  const { data } = useQuery({
    queryKey: ["budget-entries", householdId, "from", since],
    queryFn: () => fetchBudgetEntries({ householdId, dateFrom: since }),
    staleTime: 30_000,
  });
  const { rows, total } = useMemo(() => categoryTotals(data, type, period, today, currency), [data, type, period, today, currency]);
  const money = (v) => formatCurrencyForDisplay(v, currency, { includeCode: false });
  const noun = PERIODS.find((p) => p.value === period).noun;
  const typeLabel = type === "expense" ? "Expenses" : "Income";

  return (
    <Card
      title={`${typeLabel} by category`}
      subtitle={type === "expense" ? "Card payments are left out so nothing is counted twice" : "Money coming in, by category"}
    >
      <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", margin: "0.5rem 0 0.75rem" }}>
        <Choice options={TYPES} value={type} onChange={setType} label="Expenses or income" />
        <Choice options={PERIODS} value={period} onChange={setPeriod} label="Time period" />
      </div>
      {rows.length === 0 ? (
        <p style={{ margin: 0, fontSize: "0.875rem", color: "var(--text-secondary)" }}>
          No {typeLabel.toLowerCase()} {noun} yet.
        </p>
      ) : (
        <>
          <div style={{ fontSize: "0.75rem", color: "var(--text-secondary)" }}>Total {noun}</div>
          <div
            style={{ fontFamily: "var(--font-mono)", fontWeight: 700, fontSize: "1.25rem", color: "var(--text)", marginBottom: "0.75rem" }}
          >
            {money(total)}
          </div>
          <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "grid", gap: "0.6rem" }} aria-label={`${typeLabel} by category`}>
            {rows.map((r) => (
              <li key={r.category}>
                <div
                  style={{ display: "flex", justifyContent: "space-between", fontSize: "0.875rem", gap: "0.5rem", color: "var(--text)" }}
                >
                  <span>{getBudgetCategoryLabel(r.category)}</span>
                  <span style={{ fontFamily: "var(--font-mono)", color: "var(--text-secondary)" }}>
                    {money(r.amount)} · {Math.round(r.sharePct)}%
                  </span>
                </div>
                <div
                  aria-hidden="true"
                  style={{ height: "0.4rem", background: "var(--border)", borderRadius: "999px", marginTop: "0.25rem", overflow: "hidden" }}
                >
                  <div
                    style={{
                      width: `${r.sharePct}%`,
                      height: "100%",
                      background: type === "income" ? "var(--success)" : "var(--text-secondary)",
                    }}
                  />
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
      <p style={{ margin: "0.75rem 0 0", fontSize: "0.875rem" }}>
        <Link to="/expenses" style={{ color: "var(--text)", textDecoration: "underline", fontWeight: 600 }}>
          See all {type === "expense" ? "expenses" : "income"} →
        </Link>
      </p>
    </Card>
  );
}
