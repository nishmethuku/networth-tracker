import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from "recharts";
import Card from "./Card";
import EmptyState from "./EmptyState";
import ConfirmDeleteModal from "./ConfirmDeleteModal";
import LoadingState from "./LoadingState";
import ErrorState from "./ErrorState";
import { useToast } from "../contexts/ToastContext";
import { useHousehold } from "../contexts/HouseholdContext";
import {
  fetchLiabilities,
  createLiability,
  updateLiability,
  deleteLiability,
  recordLiabilityPayment,
  fetchHoldings,
  fetchLiabilitySchedule,
  fetchLiabilityHistory,
  ApiError,
} from "../api";
import { formatCurrencyForDisplay, formatCurrencyCompact, formatDateISO, formatPercent, todayISO } from "../utils/formatters";
import { getDefaultDisplayCurrency } from "../hooks/useDisplayCurrencyPreference";
import { CURRENCIES, LIABILITY_TYPE_OPTIONS, getLiabilityTypeLabel } from "../constants/enums";
import { projectPayoff, monthsToPayoff } from "../utils/debtPayoff";
import { refreshMoneyViews } from "../utils/refreshMoneyViews";
import { sortAz } from "../utils/sortAz";

const inputStyle = {
  width: "100%",
  padding: "0.625rem 0.875rem",
  borderRadius: "var(--radius)",
  border: "1px solid var(--border)",
  background: "var(--card)",
  color: "var(--text)",
  fontSize: "0.9375rem",
};
const LAST_SOURCE_KEY = "nw.lastPaymentSource";
const labelStyle = { fontSize: "0.8125rem", color: "var(--text-secondary)", display: "block", marginBottom: "0.35rem" };

const LIABILITY_ICONS = {
  mortgage: "🏠",
  credit_card: "💳",
  auto_loan: "🚗",
  student_loan: "🎓",
  personal_loan: "🤝",
  line_of_credit: "🏦",
  other: "📄",
};

const emptyForm = {
  name: "",
  liability_type: "mortgage",
  currency: getDefaultDisplayCurrency(),
  current_balance: "",
  original_amount: "",
  interest_rate: "",
  monthly_payment: "",
  payment_due_date: "",
  remaining_months: "",
  auto_update: false,
  notes: "",
};

export function LiabilityForm({ initial, onSubmit, onCancel, submitting }) {
  const [form, setForm] = useState(initial ?? emptyForm);

  function handleSubmit(e) {
    e.preventDefault();
    onSubmit({
      name: form.name,
      liability_type: form.liability_type,
      currency: form.currency,
      current_balance: parseFloat(form.current_balance) || 0,
      original_amount: form.original_amount === "" ? null : parseFloat(form.original_amount),
      interest_rate: form.interest_rate === "" ? null : parseFloat(form.interest_rate),
      monthly_payment: form.monthly_payment === "" ? null : parseFloat(form.monthly_payment),
      payment_due_date: form.payment_due_date || null,
      remaining_months: form.remaining_months === "" ? null : parseInt(form.remaining_months, 10),
      auto_update: form.auto_update,
      notes: form.notes || null,
    });
  }

  return (
    <form onSubmit={handleSubmit}>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: "1rem", marginBottom: "1rem" }}>
        <div>
          <label style={labelStyle} htmlFor="liability-name">
            Name
          </label>
          <input
            id="liability-name"
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            placeholder="e.g., Home mortgage"
            style={inputStyle}
            required
          />
        </div>
        <div>
          <label style={labelStyle} htmlFor="liability-type">
            Type
          </label>
          <select
            id="liability-type"
            value={form.liability_type}
            onChange={(e) => setForm({ ...form, liability_type: e.target.value })}
            style={inputStyle}
          >
            {LIABILITY_TYPE_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label style={labelStyle} htmlFor="liability-currency">
            Currency
          </label>
          <select
            id="liability-currency"
            value={form.currency}
            onChange={(e) => setForm({ ...form, currency: e.target.value })}
            style={inputStyle}
          >
            {CURRENCIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label style={labelStyle} htmlFor="liability-current-balance">
            Current balance
          </label>
          <input
            id="liability-current-balance"
            type="number"
            step="any"
            min="0"
            value={form.current_balance}
            onChange={(e) => setForm({ ...form, current_balance: e.target.value })}
            style={inputStyle}
            required
          />
        </div>
        <div>
          <label style={labelStyle} htmlFor="liability-original-amount">
            Original amount (optional)
          </label>
          <input
            id="liability-original-amount"
            type="number"
            step="any"
            min="0"
            value={form.original_amount}
            onChange={(e) => setForm({ ...form, original_amount: e.target.value })}
            style={inputStyle}
          />
        </div>
        <div>
          <label style={labelStyle} htmlFor="liability-interest-rate">
            Interest rate % (optional)
          </label>
          <input
            id="liability-interest-rate"
            type="number"
            step="any"
            min="0"
            value={form.interest_rate}
            onChange={(e) => setForm({ ...form, interest_rate: e.target.value })}
            style={inputStyle}
          />
        </div>
        <div>
          <label style={labelStyle} htmlFor="liability-monthly-payment">
            Monthly payment (optional)
          </label>
          <input
            id="liability-monthly-payment"
            type="number"
            step="any"
            min="0"
            value={form.monthly_payment}
            onChange={(e) => setForm({ ...form, monthly_payment: e.target.value })}
            style={inputStyle}
          />
        </div>
        <div>
          <label style={labelStyle} htmlFor="liability-due-date">
            Payment due date (optional)
          </label>
          <input
            id="liability-due-date"
            type="date"
            value={form.payment_due_date}
            onChange={(e) => setForm({ ...form, payment_due_date: e.target.value })}
            style={inputStyle}
          />
        </div>
        <div>
          <label style={labelStyle} htmlFor="liability-remaining-months">
            Remaining months (optional)
          </label>
          <input
            id="liability-remaining-months"
            type="number"
            step="1"
            min="1"
            value={form.remaining_months}
            onChange={(e) => setForm({ ...form, remaining_months: e.target.value })}
            style={inputStyle}
          />
        </div>
      </div>
      <div style={{ marginBottom: "1rem" }}>
        <label style={{ display: "flex", gap: "0.5rem", alignItems: "center", color: "var(--text)", fontSize: "0.875rem" }}>
          <input type="checkbox" checked={form.auto_update} onChange={(e) => setForm({ ...form, auto_update: e.target.checked })} />
          Update the balance automatically each month
        </label>
        {form.auto_update && (
          <p style={{ fontSize: "0.8125rem", color: "var(--text-muted)", marginTop: "0.35rem" }}>
            Needs the interest rate and remaining months. Leave the monthly payment blank and it is worked out for you (EMI). Each month the
            interest is added to the balance and the payment is taken off, starting on the due date.
          </p>
        )}
      </div>
      <div style={{ marginBottom: "1rem" }}>
        <label style={labelStyle} htmlFor="liability-notes">
          Notes (optional)
        </label>
        <input id="liability-notes" value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} style={inputStyle} />
      </div>
      <div style={{ display: "flex", gap: "0.75rem" }}>
        <button
          type="submit"
          disabled={submitting}
          style={{
            padding: "0.625rem 1.25rem",
            borderRadius: "var(--radius)",
            border: "none",
            background: "var(--primary)",
            color: "var(--text-inverse)",
            cursor: "pointer",
            fontWeight: 600,
            fontSize: "0.875rem",
          }}
        >
          {submitting ? "Saving…" : "Save"}
        </button>
        <button
          type="button"
          onClick={onCancel}
          style={{
            padding: "0.625rem 1.25rem",
            borderRadius: "var(--radius)",
            border: "1px solid var(--border)",
            background: "var(--card)",
            color: "var(--text)",
            cursor: "pointer",
            fontWeight: 500,
            fontSize: "0.875rem",
          }}
        >
          Cancel
        </button>
      </div>
    </form>
  );
}

function PayoffCalculator({ liability }) {
  const [monthlyPayment, setMonthlyPayment] = useState(() =>
    // Start from the payment saved on the loan; only guess (pay it off in
    // about two years) when none was entered.
    liability.monthlyPayment > 0 ? liability.monthlyPayment : Math.max(1, Math.round(liability.currentBalance / 24)),
  );

  const points = useMemo(
    () =>
      projectPayoff({
        balance: liability.currentBalance,
        annualRatePct: liability.interestRate || 0,
        monthlyPayment: Number(monthlyPayment) || 0,
      }),
    [liability.currentBalance, liability.interestRate, monthlyPayment],
  );
  const months = monthsToPayoff(points);
  const totalInterest = points[points.length - 1]?.interestPaid ?? 0;

  return (
    <div style={{ marginTop: "0.75rem", padding: "0.875rem", borderRadius: "var(--radius)", background: "var(--bg-secondary)" }}>
      <div style={{ display: "flex", gap: "1rem", alignItems: "flex-end", flexWrap: "wrap", marginBottom: "0.75rem" }}>
        <div>
          <label style={{ fontSize: "0.75rem", color: "var(--text-secondary)", display: "block", marginBottom: "0.25rem" }}>
            Monthly payment
          </label>
          <input
            type="number"
            step="any"
            min="0"
            value={monthlyPayment}
            onChange={(e) => setMonthlyPayment(e.target.value)}
            style={{ ...inputStyle, width: 140 }}
          />
        </div>
        {liability.interestRate == null && (
          <div style={{ fontSize: "0.75rem", color: "var(--text-muted)" }}>No interest rate set — assuming 0%.</div>
        )}
      </div>
      {months != null ? (
        <div style={{ fontSize: "0.875rem", color: "var(--text)" }}>
          Paid off in <strong>{months}</strong> month{months === 1 ? "" : "s"} ({(months / 12).toFixed(1)} yrs), paying{" "}
          <strong>{formatCurrencyForDisplay(totalInterest, liability.currency, { includeCode: false })}</strong> in total interest.
        </div>
      ) : (
        <div style={{ fontSize: "0.875rem", color: "var(--danger)" }}>
          At this payment, the balance never shrinks — increase it above the monthly interest to see a payoff date.
        </div>
      )}
      {points.length > 1 && (
        <div style={{ width: "100%", height: 160, marginTop: "0.75rem" }}>
          <ResponsiveContainer>
            <LineChart data={points}>
              <CartesianGrid strokeDasharray="3 3" stroke="rgba(128,128,128,0.1)" />
              <XAxis dataKey="month" tick={{ fontSize: 10, fill: "var(--text-muted)" }} tickFormatter={(m) => `${m}mo`} />
              <YAxis
                tick={{ fontSize: 10, fill: "var(--text-muted)" }}
                tickFormatter={(v) => formatCurrencyCompact(v, liability.currency)}
                width={56}
              />
              <Tooltip
                formatter={(v) => formatCurrencyForDisplay(v, liability.currency)}
                labelFormatter={(m) => `Month ${m}`}
                contentStyle={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 6 }}
              />
              <Line type="monotone" dataKey="balance" stroke="var(--danger)" strokeWidth={2} dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}

function RecordPaymentForm({ liability, onDone }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [amount, setAmount] = useState(liability.monthlyPayment ? String(liability.monthlyPayment) : "");
  const [date, setDate] = useState(todayISO());
  const [source, setSource] = useState("");
  const sourceTouched = useRef(false);

  const { data: cashHoldings, isLoading: loadingAccounts } = useQuery({
    queryKey: ["holdings", "cash"],
    queryFn: () => fetchHoldings({ assetType: "cash", summary: true }),
  });

  // Start from the account used last time, or the only cash account there is, so a bill payment
  // takes the money out of an account unless the person says otherwise.
  useEffect(() => {
    if (!cashHoldings || sourceTouched.current || source) return;
    let remembered = "";
    try {
      remembered = localStorage.getItem(LAST_SOURCE_KEY) || "";
    } catch {
      /* storage can be blocked */
    }
    const pick = cashHoldings.find((c) => String(c.id) === remembered) || (cashHoldings.length === 1 ? cashHoldings[0] : null);
    if (pick) setSource(String(pick.id));
  }, [cashHoldings, source]);

  const mutation = useMutation({
    mutationFn: () =>
      recordLiabilityPayment(liability.id, {
        amount: parseFloat(amount),
        payment_date: date,
        currency: liability.currency,
        ...(source && source !== "none" ? { funding_source_holding_id: Number(source) } : {}),
      }),
    onSuccess: (result) => {
      refreshMoneyViews(queryClient);
      try {
        if (source && source !== "none") localStorage.setItem(LAST_SOURCE_KEY, source);
      } catch {
        /* storage can be blocked */
      }
      const account = result.fundingSource
        ? ` The account you paid from is now ${formatCurrencyForDisplay(result.fundingSource.newBalance, result.fundingSource.currency, { includeCode: false })}.`
        : "";
      toast.success(
        `Payment recorded. ${liability.name} is now ${formatCurrencyForDisplay(result.liability.currentBalance, liability.currency, { includeCode: false })}.${account}`,
      );
      onDone();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Failed to record payment"),
  });

  // With cash accounts to choose from, the person must say which one paid (or that none did), so a
  // payment is never recorded against no account by accident.
  const mustChoose = loadingAccounts || ((cashHoldings || []).length > 0 && source === "");
  const valid = parseFloat(amount) > 0 && !mustChoose;
  const idBase = `pay-${liability.id}`;

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (valid) mutation.mutate();
      }}
      style={{ marginTop: "0.75rem", padding: "0.75rem", border: "1px solid var(--border-light)", borderRadius: "var(--radius)" }}
    >
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: "0.75rem" }}>
        <div>
          <label htmlFor={`${idBase}-amount`} style={labelStyle}>
            Amount ({liability.currency})
          </label>
          <input
            id={`${idBase}-amount`}
            type="number"
            min="0"
            step="0.01"
            inputMode="decimal"
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            style={inputStyle}
          />
        </div>
        <div>
          <label htmlFor={`${idBase}-date`} style={labelStyle}>
            Date
          </label>
          <input
            id={`${idBase}-date`}
            type="date"
            value={date}
            max={todayISO()}
            onChange={(e) => setDate(e.target.value)}
            style={inputStyle}
          />
        </div>
        <div>
          <label htmlFor={`${idBase}-source`} style={labelStyle}>
            Paid from
          </label>
          <select
            id={`${idBase}-source`}
            value={source}
            onChange={(e) => {
              sourceTouched.current = true;
              setSource(e.target.value);
            }}
            style={inputStyle}
          >
            <option value="" disabled>
              {loadingAccounts ? "Loading your accounts..." : "Choose an account"}
            </option>
            <option value="none">Not from an account (only lower the balance)</option>
            {(cashHoldings || []).map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
                {c.account ? ` (${c.account})` : ""}
              </option>
            ))}
          </select>
        </div>
      </div>
      <p style={{ fontSize: "0.75rem", color: "var(--text-muted)", margin: "0.6rem 0 0" }}>
        This lowers the balance
        {loadingAccounts ? (
          ". Loading your accounts, the first load can take a few seconds"
        ) : source === "" ? (
          ". Choose which account the money came from"
        ) : source !== "none" ? (
          " and takes the money out of the account you picked"
        ) : (
          <strong style={{ color: "var(--warning)" }}>, but no account is debited. Pick one above to take the money out of it</strong>
        )}
        . It is not added to Budget expenses, so spending is not counted twice.
      </p>
      <div style={{ display: "flex", gap: "0.75rem", marginTop: "0.75rem" }}>
        <button
          type="submit"
          disabled={!valid || mutation.isPending}
          style={{
            padding: "0.5rem 1rem",
            borderRadius: "var(--radius)",
            border: "none",
            background: "var(--primary)",
            color: "var(--text-inverse)",
            fontWeight: 600,
            cursor: valid ? "pointer" : "not-allowed",
            opacity: valid ? 1 : 0.6,
          }}
        >
          {mutation.isPending ? "Saving…" : "Save payment"}
        </button>
        <button
          type="button"
          onClick={onDone}
          style={{ background: "none", border: "none", color: "var(--text-secondary)", cursor: "pointer", fontWeight: 500 }}
        >
          Cancel
        </button>
      </div>
    </form>
  );
}

function ScheduleView({ liability }) {
  const { data, isLoading, isError, error } = useQuery({
    queryKey: ["liability-schedule", liability.id, liability.currentBalance, liability.remainingMonths, liability.monthlyPayment],
    queryFn: () => fetchLiabilitySchedule(liability.id),
  });
  if (isLoading) return <p style={{ color: "var(--text-muted)", marginTop: "0.75rem" }}>Loading schedule…</p>;
  if (isError)
    return (
      <p role="alert" style={{ color: "var(--danger)", marginTop: "0.75rem" }}>
        {error instanceof ApiError ? error.message : "Could not load the schedule"}
      </p>
    );
  const money = (v) => formatCurrencyForDisplay(v, liability.currency, { includeCode: false, alwaysCents: true });
  return (
    <div style={{ marginTop: "0.75rem" }}>
      <p style={{ fontSize: "0.8125rem", color: "var(--text-secondary)", marginBottom: "0.5rem" }}>
        {money(data.monthly_payment)} a month · {money(data.total_interest)} total interest · {money(data.total_paid)} total paid
      </p>
      <div style={{ maxHeight: 320, overflow: "auto", border: "1px solid var(--border-light)", borderRadius: "var(--radius)" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.8125rem" }}>
          <thead>
            <tr style={{ textAlign: "right", color: "var(--text-muted)" }}>
              <th scope="col" style={{ textAlign: "left", padding: "0.4rem" }}>
                Date
              </th>
              <th scope="col" style={{ padding: "0.4rem" }}>
                Interest
              </th>
              <th scope="col" style={{ padding: "0.4rem" }}>
                Principal
              </th>
              <th scope="col" style={{ padding: "0.4rem" }}>
                Balance
              </th>
            </tr>
          </thead>
          <tbody>
            {data.rows.map((r) => (
              <tr key={r.month} style={{ textAlign: "right", fontFamily: "var(--font-mono)", color: "var(--text)" }}>
                <td style={{ textAlign: "left", padding: "0.3rem 0.4rem" }}>{r.date || `Month ${r.month}`}</td>
                <td style={{ padding: "0.3rem 0.4rem" }}>{money(r.interest)}</td>
                <td style={{ padding: "0.3rem 0.4rem" }}>{money(r.principal)}</td>
                <td style={{ padding: "0.3rem 0.4rem" }}>{money(r.balance)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function LiabilityHistory({ liability }) {
  const { data, isLoading, isError } = useQuery({
    queryKey: ["liability-history", liability.id],
    queryFn: () => fetchLiabilityHistory(liability.id),
  });
  const cell = { padding: "0.5rem 0.6rem" };
  if (isLoading) return <p style={{ fontSize: "0.875rem", color: "var(--text-muted)" }}>Loading history…</p>;
  if (isError) return <p style={{ fontSize: "0.875rem", color: "var(--danger)" }}>Could not load the history.</p>;
  if (!data || data.length === 0) {
    return <p style={{ fontSize: "0.875rem", color: "var(--text-muted)" }}>No expenses or payments on {liability.name} yet.</p>;
  }
  return (
    <div style={{ overflowX: "auto", marginTop: "0.5rem" }}>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.875rem" }}>
        <thead>
          <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border)" }}>
            <th style={cell}>Date</th>
            <th style={cell}>Description</th>
            <th style={cell}>Paid from</th>
            <th style={{ ...cell, textAlign: "right" }}>Amount</th>
          </tr>
        </thead>
        <tbody>
          {data.map((r, i) => (
            <tr key={`${r.date}-${i}`} style={{ borderBottom: "1px solid var(--border-light)" }}>
              <td style={cell}>{formatDateISO(r.date)}</td>
              <td style={cell}>
                {r.kind === "payment" ? "Payment" : "Expense"}
                {r.description && r.description !== "Payment" ? `: ${r.description}` : ""}
              </td>
              <td style={cell}>{r.paid_from || ""}</td>
              <td
                style={{
                  ...cell,
                  textAlign: "right",
                  fontFamily: "var(--font-mono)",
                  color: r.kind === "payment" ? "var(--success)" : "var(--danger)",
                }}
              >
                {r.kind === "payment" ? "−" : "+"}
                {formatCurrencyForDisplay(r.amount, r.currency, { includeCode: false })}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function LiabilityRow({ liability, displayCurrency, onEdit, onDelete }) {
  const [showHistory, setShowHistory] = useState(false);
  const [showCalc, setShowCalc] = useState(false);
  const [showPay, setShowPay] = useState(false);
  const [showSchedule, setShowSchedule] = useState(false);
  const canSchedule = liability.interestRate != null && !!liability.remainingMonths;
  const progressPct =
    liability.originalAmount && liability.originalAmount > 0
      ? Math.max(0, Math.min(100, 100 - (liability.currentBalance / liability.originalAmount) * 100))
      : null;

  return (
    <div style={{ padding: "1rem 0", borderBottom: "1px solid var(--border-light)" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: "1rem", flexWrap: "wrap" }}>
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
            <span style={{ fontSize: "1.125rem" }}>{LIABILITY_ICONS[liability.liabilityType] || "📄"}</span>
            <button
              type="button"
              aria-expanded={showHistory}
              onClick={() => setShowHistory((v) => !v)}
              title="Show history"
              style={{
                background: "transparent",
                border: "none",
                padding: 0,
                cursor: "pointer",
                fontWeight: 600,
                color: "var(--text)",
                fontSize: "inherit",
                textDecoration: "underline dotted",
              }}
            >
              <span aria-hidden="true">{showHistory ? "▾ " : "▸ "}</span>
              <span>{liability.name}</span>
            </button>
          </div>
          <div style={{ fontSize: "0.8125rem", color: "var(--text-muted)", marginTop: "0.2rem" }}>
            {getLiabilityTypeLabel(liability.liabilityType)}
            {liability.interestRate != null && ` · ${formatPercent(liability.interestRate, 2)} APR`}
            {liability.monthlyPayment != null &&
              ` · ${formatCurrencyForDisplay(liability.monthlyPayment, liability.currency, { includeCode: false })}/mo`}
            {liability.paymentDueDate && ` · due ${liability.paymentDueDate}`}
          </div>
          {liability.autoUpdate && liability.nextAutoDate && (
            <div style={{ fontSize: "0.75rem", color: "var(--text-muted)", marginTop: "0.15rem" }}>
              Updates automatically · next on {liability.nextAutoDate} · {liability.remainingMonths} months left
            </div>
          )}
        </div>
        <div style={{ textAlign: "right" }}>
          <div style={{ fontFamily: "var(--font-mono)", fontWeight: 600, color: "var(--danger)", fontSize: "1.0625rem" }}>
            {formatCurrencyForDisplay(liability.currentBalance, liability.currency, { includeCode: false })}
          </div>
          {liability.currency !== displayCurrency && (
            <div style={{ fontSize: "0.75rem", color: "var(--text-muted)" }}>
              ≈ {formatCurrencyCompact(liability.displayBalance, displayCurrency)}
            </div>
          )}
        </div>
      </div>
      {progressPct != null && (
        <div style={{ marginTop: "0.6rem" }}>
          <div style={{ height: 6, borderRadius: 3, background: "var(--bg-secondary)", overflow: "hidden" }}>
            <div style={{ height: "100%", width: `${progressPct}%`, background: "var(--success)", borderRadius: 3 }} />
          </div>
          <div style={{ fontSize: "0.75rem", color: "var(--text-muted)", marginTop: "0.25rem" }}>{progressPct.toFixed(0)}% paid off</div>
        </div>
      )}
      <div style={{ display: "flex", gap: "1rem", marginTop: "0.6rem", flexWrap: "wrap" }}>
        <button
          onClick={() => setShowPay((v) => !v)}
          aria-expanded={showPay}
          style={{
            fontSize: "0.8125rem",
            color: "var(--primary)",
            background: "none",
            border: "none",
            cursor: "pointer",
            padding: 0,
            fontWeight: 600,
          }}
        >
          Record payment
        </button>
        <button
          onClick={() => setShowCalc((v) => !v)}
          style={{
            fontSize: "0.8125rem",
            color: "var(--primary)",
            background: "none",
            border: "none",
            cursor: "pointer",
            padding: 0,
            fontWeight: 500,
          }}
        >
          {showCalc ? "Hide payoff calculator" : "Payoff calculator"}
        </button>
        {canSchedule && (
          <button
            onClick={() => setShowSchedule((v) => !v)}
            aria-expanded={showSchedule}
            style={{
              fontSize: "0.8125rem",
              color: "var(--primary)",
              background: "none",
              border: "none",
              cursor: "pointer",
              padding: 0,
              fontWeight: 500,
            }}
          >
            {showSchedule ? "Hide schedule" : "Payment schedule"}
          </button>
        )}
        <button
          onClick={() => onEdit(liability)}
          style={{
            fontSize: "0.8125rem",
            color: "var(--primary)",
            background: "none",
            border: "none",
            cursor: "pointer",
            padding: 0,
            fontWeight: 500,
          }}
        >
          Edit
        </button>
        <button
          onClick={() => onDelete(liability)}
          style={{
            fontSize: "0.8125rem",
            color: "var(--danger)",
            background: "none",
            border: "none",
            cursor: "pointer",
            padding: 0,
            fontWeight: 500,
          }}
        >
          Delete
        </button>
      </div>
      {showHistory && <LiabilityHistory liability={liability} />}
      {showPay && <RecordPaymentForm liability={liability} onDone={() => setShowPay(false)} />}
      {showCalc && <PayoffCalculator liability={liability} />}
      {showSchedule && <ScheduleView liability={liability} />}
    </div>
  );
}

export default function Liabilities() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [currency] = useState(getDefaultDisplayCurrency);
  const [showForm, setShowForm] = useState(false);
  const [editing, setEditing] = useState(null);
  const [deleting, setDeleting] = useState(null);

  const { currentHouseholdId } = useHousehold();

  const {
    data: liabilities,
    isLoading,
    isError,
    error,
    refetch,
  } = useQuery({
    queryKey: ["liabilities", currency, currentHouseholdId],
    queryFn: () => fetchLiabilities({ currency, householdId: currentHouseholdId }),
  });

  const createMutation = useMutation({
    mutationFn: createLiability,
    onSuccess: (liability) => {
      queryClient.invalidateQueries({ queryKey: ["liabilities"] });
      queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      toast.success(`${liability.name} added`);
      setShowForm(false);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Failed to add liability"),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, payload }) => updateLiability(id, payload),
    onSuccess: (liability) => {
      queryClient.invalidateQueries({ queryKey: ["liabilities"] });
      queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      toast.success(`${liability.name} updated`);
      setEditing(null);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Failed to update liability"),
  });

  const deleteMutation = useMutation({
    mutationFn: deleteLiability,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["liabilities"] });
      queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      toast.success(deleting?.name ? `${deleting.name} deleted` : "Liability deleted");
      setDeleting(null);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Failed to delete liability"),
  });

  if (isLoading) return <LoadingState message="Loading liabilities..." />;
  if (isError) return <ErrorState error={error instanceof ApiError ? error.message : "Failed to load liabilities"} onRetry={refetch} />;

  const total = (liabilities || []).reduce((sum, l) => sum + l.displayBalance, 0);

  return (
    <div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: "0.5rem",
          flexWrap: "wrap",
          gap: "1rem",
        }}
      >
        <h1 style={{ fontSize: "2rem", fontWeight: 700, color: "var(--text)" }}>Liabilities</h1>
        {!showForm && (
          <button
            onClick={() => {
              setEditing(null);
              setShowForm(true);
            }}
            style={{
              padding: "0.625rem 1.25rem",
              borderRadius: "var(--radius)",
              border: "none",
              background: "var(--primary)",
              color: "var(--text-inverse)",
              cursor: "pointer",
              fontWeight: 600,
              fontSize: "0.875rem",
            }}
          >
            + Add Liability
          </button>
        )}
      </div>
      <p style={{ color: "var(--text-secondary)", marginBottom: "1.5rem" }}>
        Mortgages, credit cards, and loans — subtracted from your assets to get your true net worth.
      </p>

      {(showForm || editing) && (
        <div style={{ marginBottom: "1.5rem" }}>
          <Card title={editing ? "Edit Liability" : "New Liability"}>
            <LiabilityForm
              key={editing ? editing.id : "new"}
              initial={
                editing
                  ? {
                      name: editing.name,
                      liability_type: editing.liabilityType,
                      currency: editing.currency,
                      current_balance: String(editing.currentBalance),
                      original_amount: editing.originalAmount != null ? String(editing.originalAmount) : "",
                      interest_rate: editing.interestRate != null ? String(editing.interestRate) : "",
                      monthly_payment: editing.monthlyPayment != null ? String(editing.monthlyPayment) : "",
                      payment_due_date: editing.paymentDueDate || "",
                      remaining_months: editing.remainingMonths != null ? String(editing.remainingMonths) : "",
                      auto_update: !!editing.autoUpdate,
                      notes: editing.notes || "",
                    }
                  : null
              }
              submitting={createMutation.isPending || updateMutation.isPending}
              onCancel={() => {
                setShowForm(false);
                setEditing(null);
              }}
              onSubmit={(payload) => (editing ? updateMutation.mutate({ id: editing.id, payload }) : createMutation.mutate(payload))}
            />
          </Card>
        </div>
      )}

      {!liabilities || liabilities.length === 0 ? (
        <EmptyState message="No liabilities tracked yet. Add a mortgage, loan, or credit card balance to see your true net worth." />
      ) : (
        <Card title="Total liabilities" value={formatCurrencyCompact(total, currency)}>
          <div style={{ marginTop: "1rem" }}>
            {sortAz(liabilities, (l) => l.name).map((l) => (
              <LiabilityRow
                key={l.id}
                liability={l}
                displayCurrency={currency}
                onEdit={(li) => {
                  setShowForm(false);
                  setEditing(li);
                }}
                onDelete={setDeleting}
              />
            ))}
          </div>
        </Card>
      )}

      <ConfirmDeleteModal
        isOpen={!!deleting}
        assetName={deleting?.name}
        title="Delete Liability?"
        onCancel={() => setDeleting(null)}
        onConfirm={() => deleteMutation.mutate(deleting.id)}
      />
    </div>
  );
}
