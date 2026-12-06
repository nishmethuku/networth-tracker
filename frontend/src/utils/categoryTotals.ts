import { isNonSpendingCategory } from "./nonSpending";

export type CategoryPeriod = "month" | "quarter" | "year";

export interface CategoryEntry {
  entryType: string;
  entryDate: string;
  amount: number;
  currency: string;
  category: string;
}

export interface CategoryRow {
  category: string;
  amount: number;
  sharePct: number;
}

/** First day (YYYY-MM-DD) of the month, quarter or year that contains `today`. */
export function periodStart(today: string, period: CategoryPeriod): string {
  const year = today.slice(0, 4);
  const month = Number(today.slice(5, 7));
  if (period === "year") return `${year}-01-01`;
  if (period === "quarter") return `${year}-${String(Math.floor((month - 1) / 3) * 3 + 1).padStart(2, "0")}-01`;
  return `${year}-${String(month).padStart(2, "0")}-01`;
}

/** Totals per category for expenses or income from the start of the period until today, biggest first. Card payments are left out of expenses so nothing is counted twice. */
export function categoryTotals(
  entries: CategoryEntry[] | null | undefined,
  type: "expense" | "income",
  period: CategoryPeriod,
  today: string,
  currency: string,
): { rows: CategoryRow[]; total: number } {
  const start = periodStart(today, period);
  const sums = new Map<string, number>();
  let total = 0;
  for (const e of entries ?? []) {
    if (e.entryType !== type || e.currency !== currency) continue;
    if (e.entryDate < start || e.entryDate > today) continue;
    if (type === "expense" && isNonSpendingCategory(e.category)) continue;
    sums.set(e.category, (sums.get(e.category) ?? 0) + e.amount);
    total += e.amount;
  }
  const rows = [...sums.entries()]
    .map(([category, amount]) => ({ category, amount, sharePct: total > 0 ? (amount / total) * 100 : 0 }))
    .sort((a, b) => b.amount - a.amount);
  return { rows, total };
}
