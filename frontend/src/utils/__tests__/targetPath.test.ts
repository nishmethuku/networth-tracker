import { describe, expect, it } from "vitest";
import { MONTHLY_RATE, monthsToTarget, targetFor, targetRows } from "../targetPath";

describe("targetPath", () => {
  it("counts months to June 2030", () => {
    expect(monthsToTarget("2030-06-01")).toBe(0);
    expect(monthsToTarget("2030-05-20")).toBe(1);
    expect(monthsToTarget("2026-12-06")).toBe(42);
  });

  it("works the goal backwards at the monthly rate", () => {
    expect(targetFor("2030-06-01", 1000)).toBeCloseTo(1000, 6);
    expect(targetFor("2030-05-01", 1000)).toBeCloseTo(1000 / (1 + MONTHLY_RATE), 6);
    // Each month is the next month divided by 1 + rate.
    expect(targetFor("2026-11-01", 1000) * (1 + MONTHLY_RATE)).toBeCloseTo(targetFor("2026-12-01", 1000), 6);
  });

  it("lists every month up to the target and attaches the latest saved net worth", () => {
    const rows = targetRows("2030-04", 1000, [
      { date: "2030-04-02", netWorth: 10 },
      { date: "2030-04-20", netWorth: 20 },
    ]);
    expect(rows.map((r) => r.month)).toEqual(["2030-04", "2030-05", "2030-06"]);
    expect(rows[0].actual).toBe(20);
    expect(rows[1].actual).toBeNull();
  });
});
