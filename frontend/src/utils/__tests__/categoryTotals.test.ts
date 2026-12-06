import { describe, expect, it } from "vitest";
import { categoryTotals, periodRange, topEntries } from "../categoryTotals";

const e = (entryType: string, entryDate: string, amount: number, category: string, currency = "USD") => ({
  entryType,
  entryDate,
  amount,
  currency,
  category,
});

describe("categoryTotals", () => {
  it("finds the first and last day of the month, quarter and year", () => {
    expect(periodRange("2026-12-06", "month")).toEqual({ start: "2026-12-01", end: "2026-12-31" });
    expect(periodRange("2026-09-15", "month")).toEqual({ start: "2026-09-01", end: "2026-09-30" });
    expect(periodRange("2026-02-10", "month").end).toBe("2026-02-28");
    expect(periodRange("2026-12-06", "quarter")).toEqual({ start: "2026-10-01", end: "2026-12-31" });
    expect(periodRange("2026-05-20", "quarter")).toEqual({ start: "2026-04-01", end: "2026-06-30" });
    expect(periodRange("2026-12-06", "year")).toEqual({ start: "2026-01-01", end: "2026-12-31" });
  });

  it("adds up each category for the chosen period, biggest first", () => {
    const entries = [
      e("expense", "2026-12-02", 100, "food"),
      e("expense", "2026-11-20", 300, "food"),
      e("expense", "2026-10-05", 50, "travel"),
      e("expense", "2026-09-30", 999, "travel"),
      e("income", "2026-12-01", 5000, "salary"),
      e("expense", "2026-12-03", 10, "food", "INR"),
    ];
    const month = categoryTotals(entries, "expense", "month", "2026-12-06", "USD");
    expect(month.rows.map((r) => [r.category, r.amount])).toEqual([["food", 100]]);
    const quarter = categoryTotals(entries, "expense", "quarter", "2026-12-06", "USD");
    expect(quarter.rows.map((r) => [r.category, r.amount])).toEqual([
      ["food", 400],
      ["travel", 50],
    ]);
    expect(quarter.total).toBe(450);
    const september = categoryTotals(entries, "expense", "month", "2026-09-10", "USD");
    expect(september.rows.map((r) => [r.category, r.amount])).toEqual([["travel", 999]]);
    const income = categoryTotals(entries, "income", "year", "2026-12-06", "USD");
    expect(income.rows).toEqual([{ category: "salary", amount: 5000, sharePct: 100 }]);
  });

  it("lists the biggest single entries in the period", () => {
    const entries = [
      { ...e("expense", "2026-12-02", 100, "food"), id: 1 },
      { ...e("expense", "2026-12-04", 300, "rent"), id: 2 },
      { ...e("expense", "2026-11-04", 900, "travel"), id: 3 },
      { ...e("income", "2026-12-01", 5000, "salary"), id: 4 },
    ];
    expect(topEntries(entries, "expense", "month", "2026-12-06", "USD").map((x) => x.id)).toEqual([2, 1]);
    expect(topEntries(entries, "expense", "quarter", "2026-12-06", "USD", 1).map((x) => x.id)).toEqual([3]);
    expect(topEntries(entries, "income", "year", "2026-12-06", "USD").map((x) => x.id)).toEqual([4]);
  });
});
