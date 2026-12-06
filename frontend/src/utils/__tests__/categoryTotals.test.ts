import { describe, expect, it } from "vitest";
import { categoryTotals, periodStart } from "../categoryTotals";

const e = (entryType: string, entryDate: string, amount: number, category: string, currency = "USD") => ({
  entryType,
  entryDate,
  amount,
  currency,
  category,
});

describe("categoryTotals", () => {
  it("finds the start of the month, quarter and year", () => {
    expect(periodStart("2026-12-06", "month")).toBe("2026-12-01");
    expect(periodStart("2026-12-06", "quarter")).toBe("2026-10-01");
    expect(periodStart("2026-05-20", "quarter")).toBe("2026-04-01");
    expect(periodStart("2026-12-06", "year")).toBe("2026-01-01");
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
    const income = categoryTotals(entries, "income", "year", "2026-12-06", "USD");
    expect(income.rows).toEqual([{ category: "salary", amount: 5000, sharePct: 100 }]);
  });
});
