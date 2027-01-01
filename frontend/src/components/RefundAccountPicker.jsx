import { useQuery } from "@tanstack/react-query";
import { fetchHoldings } from "../api";
import { sortAz } from "../utils/sortAz";

/**
 * Shown when deleting a purchase. A purchase does not remember which account paid for it,
 * so the person can pick the account the money goes back into (or leave it alone).
 */
export default function RefundAccountPicker({ value, onChange }) {
  const { data: cashHoldings } = useQuery({
    queryKey: ["holdings", "cash"],
    queryFn: () => fetchHoldings({ assetType: "cash", summary: true }),
  });
  if (!cashHoldings?.length) return null;
  return (
    <div style={{ marginBottom: "1.25rem" }}>
      <label
        htmlFor="refund-account"
        style={{ fontSize: "0.8125rem", color: "var(--text-secondary)", display: "block", marginBottom: "0.25rem" }}
      >
        Put the money back into
      </label>
      <select
        id="refund-account"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        style={{
          width: "100%",
          padding: "0.625rem",
          borderRadius: "var(--radius)",
          border: "1px solid var(--border)",
          background: "var(--bg)",
          color: "var(--text)",
        }}
      >
        <option value="">Do not change any account</option>
        {sortAz(cashHoldings, (c) => c.name).map((c) => (
          <option key={c.id} value={c.id}>
            {c.name}
            {c.account ? ` (${c.account})` : ""}
          </option>
        ))}
      </select>
    </div>
  );
}
