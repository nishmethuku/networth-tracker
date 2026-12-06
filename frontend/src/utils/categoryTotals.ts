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

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

function lastDay(year: number, month: number): number {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

/** First and last day (YYYY-MM-DD) of the month, quarter or year that contains `anchor`. */
export function periodRange(anchor: string, period: CategoryPeriod): { start: string; end: string } {
  const year = Number(anchor.slice(0, 4));
  const month = Number(anchor.slice(5, 7));
  if (period === "year") return { start: `${year}-01-01`, end: `${year}-12-31` };
  if (period === "quarter") {
    const first = Math.floor((month - 1) / 3) * 3 + 1;
    const last = first + 2;
    return { start: `${year}-${pad(first)}-01`, end: `${year}-${pad(last)}-${pad(lastDay(year, last))}` };
  }
  return { start: `${year}-${pad(month)}-01`, end: `${year}-${pad(month)}-${pad(lastDay(year, month))}` };
}

/** Totals per category for expenses or income in the month, quarter or year that contains `anchor`, biggest first. Card payments are left out of expenses so nothing is counted twice. */
export function categoryTotals(
  entries: CategoryEntry[] | null | undefined,
  type: "expense" | "income",
  period: CategoryPeriod,
  anchor: string,
  currency: string,
): { rows: CategoryRow[]; total: number } {
  const { start, end } = periodRange(anchor, period);
  const sums = new Map<string, number>();
  let total = 0;
  for (const e of entries ?? []) {
    if (e.entryType !== type || e.currency !== currency) continue;
    if (e.entryDate < start || e.entryDate > end) continue;
    if (type === "expense" && isNonSpendingCategory(e.category)) continue;
    sums.set(e.category, (sums.get(e.category) ?? 0) + e.amount);
    total += e.amount;
  }
  const rows = [...sums.entries()]
    .map(([category, amount]) => ({ category, amount, sharePct: total > 0 ? (amount / total) * 100 : 0 }))
    .sort((a, b) => b.amount - a.amount);
  return { rows, total };
}

export interface TopEntry extends CategoryEntry {
  id: string | number;
  description?: string | null;
}

/** The biggest single expenses or income entries in the period, largest first. Card payments are left out of expenses. */
export function topEntries(
  entries: TopEntry[] | null | undefined,
  type: "expense" | "income",
  period: CategoryPeriod,
  anchor: string,
  currency: string,
  limit = 10,
): TopEntry[] {
  const { start, end } = periodRange(anchor, period);
  return (entries ?? [])
    .filter(
      (e) =>
        e.entryType === type &&
        e.currency === currency &&
        e.entryDate >= start &&
        e.entryDate <= end &&
        !(type === "expense" && isNonSpendingCategory(e.category)),
    )
    .sort((a, b) => b.amount - a.amount || b.entryDate.localeCompare(a.entryDate))
    .slice(0, limit);
}
