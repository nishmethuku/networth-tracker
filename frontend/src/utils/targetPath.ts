/**
 * The net worth target path: a goal amount on a goal date, worked backwards month by month at a
 * steady monthly growth rate. The target for any month is the goal divided by (1 + rate) once
 * for every month still to go.
 */
export const TARGET_AMOUNT_INR = 1_000_000_000; // 100 crore
export const TARGET_YEAR = 2030;
export const TARGET_MONTH = 6; // June, the 1st
export const MONTHLY_RATE = 0.01426;

function monthIndex(year: number, month: number): number {
  return year * 12 + (month - 1);
}

/** Whole months from the month of `iso` to the target month (0 in the target month, negative after it). */
export function monthsToTarget(iso: string): number {
  return monthIndex(TARGET_YEAR, TARGET_MONTH) - monthIndex(Number(iso.slice(0, 4)), Number(iso.slice(5, 7)));
}

/** What net worth should be at the start of the month of `iso`, in the same currency as `goal`. */
export function targetFor(iso: string, goal: number, rate: number = MONTHLY_RATE): number {
  return goal / Math.pow(1 + rate, monthsToTarget(iso));
}

export interface TargetRow {
  month: string; // YYYY-MM
  target: number;
  actual: number | null;
}

/** Month by month rows from `fromMonth` (YYYY-MM) up to the target month, with the latest saved net worth in each month where there is one. */
export function targetRows(
  fromMonth: string,
  goal: number,
  history: { date: string; netWorth: number }[] | null | undefined,
  rate: number = MONTHLY_RATE,
): TargetRow[] {
  const latestInMonth = new Map<string, { date: string; netWorth: number }>();
  for (const p of history ?? []) {
    const m = p.date.slice(0, 7);
    const seen = latestInMonth.get(m);
    if (!seen || p.date > seen.date) latestInMonth.set(m, p);
  }
  const rows: TargetRow[] = [];
  let y = Number(fromMonth.slice(0, 4));
  let mo = Number(fromMonth.slice(5, 7));
  while (monthIndex(y, mo) <= monthIndex(TARGET_YEAR, TARGET_MONTH)) {
    const month = `${y}-${String(mo).padStart(2, "0")}`;
    rows.push({ month, target: targetFor(`${month}-01`, goal, rate), actual: latestInMonth.get(month)?.netWorth ?? null });
    mo += 1;
    if (mo > 12) {
      mo = 1;
      y += 1;
    }
  }
  return rows;
}
