import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import Card from "../Card";
import { fetchBudgetEntries } from "../../api";
import { categoryTotals } from "../../utils/categoryTotals";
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
  // Any date inside the month, quarter or year being looked at. It starts on today.
  const [anchor, setAnchor] = useState(today);
  // Every entry is fetched once, so switching to any past month, quarter or year needs no new request.
  const { data } = useQuery({
    queryKey: ["budget-entries", householdId, "all"],
    queryFn: () => fetchBudgetEntries({ householdId }),
    staleTime: 30_000,
  });
  const { rows, total } = useMemo(() => categoryTotals(data, type, period, anchor, currency), [data, type, period, anchor, currency]);
  const thisYear = Number(today.slice(0, 4));
  const firstYear = Math.min(thisYear, ...(data || []).map((e) => Number(e.entryDate.slice(0, 4))).filter(Boolean));
  const years = Array.from({ length: thisYear - firstYear + 1 }, (_, i) => thisYear - i);
  const anchorYear = Number(anchor.slice(0, 4));
  const anchorQuarter = Math.floor((Number(anchor.slice(5, 7)) - 1) / 3) + 1;
  const isCurrent =
    period === "month"
      ? anchor.slice(0, 7) === today.slice(0, 7)
      : period === "quarter"
        ? anchorYear === thisYear && anchorQuarter === Math.floor((Number(today.slice(5, 7)) - 1) / 3) + 1
        : anchorYear === thisYear;
  const pickerStyle = {
    padding: "0.35rem 0.5rem",
    fontSize: "0.8125rem",
    border: "1px solid var(--border)",
    borderRadius: "var(--radius)",
    background: "var(--card)",
    color: "var(--text)",
  };
  const money = (v) => formatCurrencyForDisplay(v, currency, { includeCode: false });
  const noun = isCurrent
    ? PERIODS.find((p) => p.value === period).noun
    : period === "month"
      ? `in ${new Date(`${anchor.slice(0, 7)}-01T00:00:00`).toLocaleString("en-US", { month: "long", year: "numeric" })}`
      : period === "quarter"
        ? `in Q${anchorQuarter} ${anchorYear}`
        : `in ${anchorYear}`;
  const typeLabel = type === "expense" ? "Expenses" : "Income";

  return (
    <Card
      title={`${typeLabel} by category`}
      subtitle={type === "expense" ? "Card payments are left out so nothing is counted twice" : "Money coming in, by category"}
    >
      <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", margin: "0.5rem 0 0.75rem" }}>
        <Choice options={TYPES} value={type} onChange={setType} label="Expenses or income" />
        <Choice options={PERIODS} value={period} onChange={setPeriod} label="Time period" />
        {period === "month" && (
          <input
            type="month"
            aria-label="Choose month"
            value={anchor.slice(0, 7)}
            max={today.slice(0, 7)}
            onChange={(e) => e.target.value && setAnchor(`${e.target.value}-01`)}
            style={pickerStyle}
          />
        )}
        {period === "quarter" && (
          <>
            <select
              aria-label="Choose quarter"
              value={anchorQuarter}
              onChange={(e) => setAnchor(`${anchorYear}-${String((Number(e.target.value) - 1) * 3 + 1).padStart(2, "0")}-01`)}
              style={pickerStyle}
            >
              {[1, 2, 3, 4].map((q) => (
                <option key={q} value={q}>
                  Q{q}
                </option>
              ))}
            </select>
            <select
              aria-label="Choose year"
              value={anchorYear}
              onChange={(e) => setAnchor(`${e.target.value}-${anchor.slice(5)}`)}
              style={pickerStyle}
            >
              {years.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </>
        )}
        {period === "year" && (
          <select
            aria-label="Choose year"
            value={anchorYear}
            onChange={(e) => setAnchor(`${e.target.value}-${anchor.slice(5)}`)}
            style={pickerStyle}
          >
            {years.map((y) => (
              <option key={y} value={y}>
                {y}
              </option>
            ))}
          </select>
        )}
        {!isCurrent && (
          <button type="button" onClick={() => setAnchor(today)} style={{ ...pickerStyle, cursor: "pointer" }}>
            Back to now
          </button>
        )}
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
