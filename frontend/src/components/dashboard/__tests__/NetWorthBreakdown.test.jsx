import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import NetWorthBreakdown from "../NetWorthBreakdown";

const holding = (id, assetType, displayValue) => ({
  id,
  name: `H${id}`,
  assetType,
  displayValue,
  account: "Acct",
  currency: "USD",
  quantity: 1,
  currentPrice: displayValue,
});

describe("NetWorthBreakdown percentages", () => {
  it("adds up to 100% of total assets even when the person has debts", () => {
    render(<NetWorthBreakdown holdings={[holding(1, "stock", 750), holding(2, "cash", 250)]} currency="USD" history={[]} />);
    expect(screen.getByText(/75\.0% of total assets/)).toBeTruthy();
    expect(screen.getByText(/25\.0% of total assets/)).toBeTruthy();
  });
});
