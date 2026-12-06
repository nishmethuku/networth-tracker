import { freshness } from "../utils/freshness";
import { useRef, useState } from "react";
import { useQuery, useMutation, useQueryClient, keepPreviousData } from "@tanstack/react-query";
import { useNavigate, useLocation, useSearchParams } from "react-router-dom";
import { fetchHoldings, deleteHolding, ApiError } from "../api";
import Card from "./Card";
import PortfolioSkeleton from "./PortfolioSkeleton";
import ErrorState from "./ErrorState";
import EmptyState from "./EmptyState";
import ConfirmDeleteModal from "./ConfirmDeleteModal";
import HoldingCard from "./HoldingCard";
import HoldingTypeGuide from "./HoldingTypeGuide";
import RecentlyDeleted from "./RecentlyDeleted";
import RenameAccount from "./RenameAccount";
import PortfolioGains from "./portfolio/PortfolioGains";
import { splitCurrentAndSold } from "../utils/soldPositions";
import useIsMobile from "../hooks/useIsMobile";
import { useHousehold } from "../contexts/HouseholdContext";
import useDisplayCurrencyPreference from "../hooks/useDisplayCurrencyPreference";
import { formatCurrencyForDisplay, formatDateISO, formatPercent, safeNumber, todayISO } from "../utils/formatters";
import { ASSET_TYPE_OPTIONS, CURRENCIES, getAssetTypeLabel, isQuantityBased } from "../constants/enums";
import { groupLots } from "../utils/groupHoldings";
import { pooledXirr } from "../utils/xirr";
import { holdingGrowthPct as gainPct, groupBuyValueAndGain, computeGroupedReturn } from "../utils/holdingReturns";

/** Applies an AI-generated filter spec (see backend/ai_service.py's
 * SEARCH_SYSTEM_PROMPT for the exact shape) against already-loaded holdings. */
function matchesFilterSpec(h, spec) {
  if (!spec) return true;
  if (spec.asset_types?.length && !spec.asset_types.includes(h.assetType)) return false;
  if (spec.countries?.length && !spec.countries.includes(h.country)) return false;
  if (spec.min_value != null && h.displayValue < spec.min_value) return false;
  if (spec.max_value != null && h.displayValue > spec.max_value) return false;

  const pct = gainPct(h);
  if (spec.min_gain_pct != null && (pct == null || pct < spec.min_gain_pct)) return false;
  if (spec.max_gain_pct != null && (pct == null || pct > spec.max_gain_pct)) return false;
  if (spec.gainers_only && (pct == null || pct <= 0)) return false;
  if (spec.losers_only && (pct == null || pct >= 0)) return false;

  if (spec.text) {
    const needle = spec.text.toLowerCase();
    const haystack = `${h.name} ${h.symbol || ""}`.toLowerCase();
    if (!haystack.includes(needle)) return false;
  }
  return true;
}

// Column key -> a getter for that column's sort value. Kept here (not
// inline per-column) so the same key works across every asset-type table,
// even though each one only shows a subset of these columns.
const SORT_ACCESSORS = {
  name: (h) => (h.symbol || h.name || "").toLowerCase(),
  quantity: (h) => h.quantity,
  avgCost: (h) => (h.quantity && h.displayCostBasis != null ? h.displayCostBasis / h.quantity : null),
  costBasis: (h) => h.displayCostBasis,
  currentPrice: (h) => (h.quantity && h.displayValue != null ? h.displayValue / h.quantity : null),
  value: (h) => h.displayValue,
  gain: (h) => (isQuantityBased(h.assetType) ? h.displayTotalGain : h.displayGain),
  xirr: (h) => h.xirr,
  growth: (h) => gainPct(h),
};

export function sortHoldings(holdings, sortKey, dir) {
  if (!sortKey || !SORT_ACCESSORS[sortKey]) return holdings;
  const accessor = SORT_ACCESSORS[sortKey];
  const sign = dir === "asc" ? 1 : -1;
  return [...holdings].sort((a, b) => {
    const av = accessor(a);
    const bv = accessor(b);
    if (av == null && bv == null) return 0;
    if (av == null) return 1; // nulls last regardless of direction
    if (bv == null) return -1;
    if (typeof av === "string") return sign * av.localeCompare(bv);
    return sign * (av - bv);
  });
}

function SortableHeader({ label, sortKey, currentSort, currentDir, onSort, hint }) {
  const active = currentSort === sortKey;
  return (
    <th style={{ padding: 0 }}>
      <button
        onClick={() => onSort(sortKey)}
        title={hint}
        style={{
          all: "unset",
          cursor: "pointer",
          display: "flex",
          alignItems: "center",
          gap: "0.25rem",
          padding: "0.75rem 0.5rem",
          width: "100%",
          boxSizing: "border-box",
          fontWeight: active ? 700 : "inherit",
          color: active ? "var(--text)" : "inherit",
        }}
        aria-label={`Sort by ${label}${active ? (currentDir === "asc" ? ", ascending" : ", descending") : ""}`}
      >
        {label}
        {active && <span style={{ fontSize: "0.7rem" }}>{currentDir === "asc" ? "▲" : "▼"}</span>}
      </button>
    </th>
  );
}

/** The date a purchase was made, from its first dated cash flow (shown on each lot row). */
function lotDate(h) {
  const first = (h.cashFlows || []).map((c) => c.date).sort()[0];
  return first ? formatDateISO(first) : "";
}

function fresh(h) {
  return freshness(h.updatedAt);
}

// XIRR is paused for now to keep the free server fast; the simple overall return still shows.
const XIRR_PAUSED = true;

function HoldingsTable({ holdings, xirrHoldings, assetType, navigate, onDelete, currency, sortKey, sortDir, onSort }) {
  const quantityBased = isQuantityBased(assetType);
  const isMobile = useIsMobile();
  const [expanded, setExpanded] = useState({});
  // Several lots of the same stock read as one position; the individual lots open underneath.
  const positions = quantityBased ? groupLots(holdings) : holdings;
  const sorted = sortHoldings(positions, sortKey, sortDir);
  const toggle = (key) => setExpanded((e) => ({ ...e, [key]: !e[key] }));
  const keyOf = (h) => `${h.symbol || h.name}|${h.currency}`;
  // One overall figure for the whole group: pooled over every dated purchase, not an average of per-lot XIRRs.
  let overall = null;
  // Sold positions are included here even when hidden from the list: money made or lost on a stock
  // you no longer hold is still part of how the whole portfolio has performed.
  const forReturn = xirrHoldings || holdings;
  const soldCount = forReturn.length - holdings.length;
  if (quantityBased && forReturn.length > 1) {
    const flows = forReturn.flatMap((h) => h.cashFlows || []);
    const totalValue = forReturn.reduce((s, h) => s + (h.displayValue || 0), 0);
    const pooled = XIRR_PAUSED ? null : pooledXirr(flows, totalValue);
    overall = pooled != null ? { returnPct: pooled * 100, isXirr: true } : computeGroupedReturn(forReturn);
  }
  const overallLine =
    overall && overall.returnPct != null ? (
      <div data-testid="overall-return" style={{ fontSize: "0.875rem", color: "var(--text-secondary)", marginBottom: "0.75rem" }}>
        Overall {overall.isXirr ? "XIRR" : "return"}:{" "}
        <strong style={{ color: overall.returnPct >= 0 ? "var(--success)" : "var(--danger)" }}>{formatPercent(overall.returnPct)}</strong>
        <span style={{ color: "var(--text-muted)" }}>
          {" "}
          across {positions.length} {positions.length === 1 ? "stock" : "stocks"} ({holdings.length} purchases
          {soldCount > 0 ? `, plus ${soldCount} sold ${soldCount === 1 ? "purchase" : "purchases"} counted in the return` : ""})
        </span>
      </div>
    ) : null;

  if (isMobile) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: "0.625rem" }}>
        {overallLine}
        {sorted.map((h) => {
          const multi = quantityBased && h.lots && h.lots.length > 1;
          const key = keyOf(h);
          if (!multi) {
            return (
              <HoldingCard key={h.id} holding={h} currency={currency} onOpen={() => navigate(`/portfolio/${h.id}`)} onDelete={onDelete} />
            );
          }
          return (
            <div key={key} style={{ display: "flex", flexDirection: "column", gap: "0.375rem" }}>
              <HoldingCard holding={h} currency={currency} onOpen={() => toggle(key)} onDelete={() => {}} />
              <div style={{ fontSize: "0.75rem", color: "var(--text-muted)", paddingLeft: "0.5rem" }}>
                {h.lots.length} purchases · tap to {expanded[key] ? "hide" : "show"}
              </div>
              {expanded[key] &&
                h.lots.map((l) => (
                  <div key={l.id} style={{ marginLeft: "0.75rem" }}>
                    <HoldingCard holding={l} currency={currency} onOpen={() => navigate(`/portfolio/${l.id}`)} onDelete={onDelete} />
                  </div>
                ))}
            </div>
          );
        })}
      </div>
    );
  }

  return (
    <div style={{ overflowX: "auto" }}>
      {overallLine}
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.875rem" }}>
        <thead>
          <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border)", background: "var(--bg-secondary)" }}>
            <SortableHeader label="Name" sortKey="name" currentSort={sortKey} currentDir={sortDir} onSort={onSort} />
            {quantityBased && (
              <SortableHeader label="Quantity" sortKey="quantity" currentSort={sortKey} currentDir={sortDir} onSort={onSort} />
            )}
            {quantityBased && (
              <SortableHeader label="Avg Cost" sortKey="avgCost" currentSort={sortKey} currentDir={sortDir} onSort={onSort} />
            )}
            {quantityBased && (
              <SortableHeader label="Cost Basis" sortKey="costBasis" currentSort={sortKey} currentDir={sortDir} onSort={onSort} />
            )}
            {quantityBased && (
              <SortableHeader label="Current Price" sortKey="currentPrice" currentSort={sortKey} currentDir={sortDir} onSort={onSort} />
            )}
            <SortableHeader label="Value" sortKey="value" currentSort={sortKey} currentDir={sortDir} onSort={onSort} />
            <SortableHeader label="Gain" sortKey="gain" currentSort={sortKey} currentDir={sortDir} onSort={onSort} />
            {quantityBased && (
              <SortableHeader
                label="Annualized (XIRR)"
                sortKey="xirr"
                currentSort={sortKey}
                currentDir={sortDir}
                onSort={onSort}
                hint="Yearly rate of return that accounts for when each purchase was made."
              />
            )}
            {quantityBased && (
              <SortableHeader
                label="Total return"
                sortKey="growth"
                currentSort={sortKey}
                currentDir={sortDir}
                onSort={onSort}
                hint="Total gain since purchase as a percentage of what you paid. Not annualized."
              />
            )}
            <th style={{ padding: "0.75rem 0.5rem" }}>Actions</th>
          </tr>
        </thead>
        <tbody>
          {sorted.flatMap((pos) => {
            const multi = quantityBased && pos.lots && pos.lots.length > 1;
            const key = keyOf(pos);
            const rows = multi && expanded[key] ? [pos, ...pos.lots.map((l) => ({ ...l, __lot: true }))] : [pos];
            return rows.map((h) => {
              const isSummary = multi && h === pos;
              const isLot = h.__lot;
              const gain = quantityBased ? h.displayTotalGain : h.displayGain;
              const positive = safeNumber(gain) >= 0;
              return (
                <tr
                  key={isLot ? `lot-${h.id}` : isSummary ? key : h.id}
                  className="portfolio-row"
                  style={{
                    borderBottom: "1px solid var(--border-light)",
                    cursor: "pointer",
                    background: isLot ? "var(--bg-secondary)" : undefined,
                  }}
                  onClick={() => (isSummary ? toggle(key) : navigate(`/portfolio/${h.id}`))}
                >
                  <td style={{ padding: "0.75rem 0.5rem" }}>
                    <div style={{ fontWeight: 600, paddingLeft: isLot ? "1.25rem" : 0 }}>
                      {isSummary && (
                        <span aria-hidden="true" style={{ display: "inline-block", width: "1.25rem", color: "var(--text-muted)" }}>
                          {expanded[key] ? "▾" : "▸"}
                        </span>
                      )}
                      {isLot ? `Purchase${lotDate(h) ? ` · ${lotDate(h)}` : ""}` : h.symbol || h.name}
                      {isSummary && <span style={{ fontWeight: 400, color: "var(--text-muted)" }}> ({pos.lots.length})</span>}
                    </div>
                    <div style={{ fontSize: "0.75rem", color: "var(--text-muted)" }}>
                      {h.country}
                      {h.account ? ` • ${h.account}` : ""}
                    </div>
                    {!quantityBased && fresh(h) && (
                      <div style={{ fontSize: "0.75rem", color: fresh(h).stale ? "var(--danger)" : "var(--text-muted)" }}>
                        {fresh(h).text}
                      </div>
                    )}
                  </td>
                  {quantityBased && (
                    <td style={{ padding: "0.75rem 0.5rem", fontFamily: "var(--font-mono)" }}>
                      {h.quantity != null ? h.quantity.toFixed(4) : "—"}
                    </td>
                  )}
                  {/* Avg Cost, Cost Basis, and Current Price all render in the
                    selected display currency, matching Value/Gain in the same
                    row -- showing a holding's own native currency here while
                    Value/Gain used the display currency mixed ₹ and $ in the
                    same row for an NSE stock being viewed in USD. */}
                  {quantityBased && (
                    <td style={{ padding: "0.75rem 0.5rem", fontFamily: "var(--font-mono)" }}>
                      {h.quantity && h.displayCostBasis != null
                        ? formatCurrencyForDisplay(h.displayCostBasis / h.quantity, currency, { includeCode: false })
                        : "—"}
                    </td>
                  )}
                  {quantityBased && (
                    <td style={{ padding: "0.75rem 0.5rem", fontFamily: "var(--font-mono)" }}>
                      {h.displayCostBasis != null ? formatCurrencyForDisplay(h.displayCostBasis, currency, { includeCode: false }) : "—"}
                    </td>
                  )}
                  {quantityBased && (
                    <td style={{ padding: "0.75rem 0.5rem", fontFamily: "var(--font-mono)", fontWeight: 500 }}>
                      {h.quantity && h.displayValue != null
                        ? formatCurrencyForDisplay(h.displayValue / h.quantity, currency, { includeCode: false })
                        : "—"}
                    </td>
                  )}
                  <td style={{ padding: "0.75rem 0.5rem", fontFamily: "var(--font-mono)", fontWeight: 600 }}>
                    {formatCurrencyForDisplay(h.displayValue, currency, { includeCode: false })}
                  </td>
                  <td style={{ padding: "0.75rem 0.5rem", color: positive ? "var(--success)" : "var(--danger)", fontWeight: 600 }}>
                    {/* display currency, matching the Value cell right above -- gain used to render in
                      the holding's own currency, mismatching the Value cell next to it and sorting
                      wrong across a mixed-currency portfolio (an INR gain would outrank a USD one). */}
                    {gain != null ? `${positive ? "+" : ""}${formatCurrencyForDisplay(gain, currency, { includeCode: false })}` : "—"}
                  </td>
                  {quantityBased && (
                    <td style={{ padding: "0.75rem 0.5rem", color: h.xirr != null && h.xirr >= 0 ? "var(--success)" : "var(--danger)" }}>
                      {h.xirr != null ? formatPercent(h.xirr * 100) : "—"}
                    </td>
                  )}
                  {quantityBased && (
                    <td
                      style={{
                        padding: "0.75rem 0.5rem",
                        color: gainPct(h) != null && gainPct(h) >= 0 ? "var(--success)" : "var(--danger)",
                      }}
                    >
                      {gainPct(h) != null ? formatPercent(gainPct(h)) : "—"}
                    </td>
                  )}
                  <td style={{ padding: "0.75rem 0.5rem", whiteSpace: "nowrap" }} onClick={(e) => e.stopPropagation()}>
                    {isSummary ? (
                      <button
                        className="portfolio-row-action"
                        onClick={() => toggle(key)}
                        style={{
                          fontSize: "0.8125rem",
                          background: "transparent",
                          border: "1px solid var(--border)",
                          color: "var(--text)",
                          padding: "0.35rem 0.75rem",
                        }}
                      >
                        {expanded[key] ? "Hide" : "Show"} purchases
                      </button>
                    ) : (
                      <>
                        {isLot && (
                          <button
                            className="portfolio-row-action"
                            onClick={() => navigate(`/portfolio/${h.id}?sell=1`)}
                            style={{
                              fontSize: "0.8125rem",
                              background: "transparent",
                              border: "1px solid var(--border)",
                              color: "var(--text)",
                              padding: "0.35rem 0.75rem",
                              marginRight: "0.4rem",
                            }}
                          >
                            Sell
                          </button>
                        )}
                        <button
                          className="portfolio-row-action"
                          onClick={() => navigate(`/portfolio/${h.id}`)}
                          style={{
                            fontSize: "0.8125rem",
                            background: "transparent",
                            border: "1px solid var(--border)",
                            color: "var(--text)",
                            padding: "0.35rem 0.75rem",
                            marginRight: "0.4rem",
                          }}
                        >
                          Edit
                        </button>
                        <button
                          className="portfolio-row-action"
                          onClick={() => onDelete(h)}
                          style={{
                            fontSize: "0.8125rem",
                            background: "var(--danger)",
                            color: "var(--text-inverse)",
                            padding: "0.35rem 0.75rem",
                          }}
                        >
                          Delete
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              );
            });
          })}
        </tbody>
      </table>
    </div>
  );
}

function SectionOrderControl({ types, onMove }) {
  const [open, setOpen] = useState(false);
  if (types.length < 2) return null;
  const btn = {
    fontSize: "0.8125rem",
    background: "transparent",
    border: "1px solid var(--border)",
    color: "var(--text)",
    padding: "0.2rem 0.6rem",
    cursor: "pointer",
  };
  return (
    <div style={{ marginBottom: "1rem" }}>
      <button type="button" style={btn} aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {open ? "Done ordering" : "Change section order"}
      </button>
      {open && (
        <ol style={{ listStyle: "none", margin: "0.75rem 0 0", padding: 0, display: "grid", gap: "0.4rem", maxWidth: "26rem" }}>
          {types.map((t, i) => (
            <li
              key={t}
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: "0.5rem",
                background: "var(--card)",
                border: "1px solid var(--border)",
                borderRadius: "var(--radius)",
                padding: "0.4rem 0.75rem",
                color: "var(--text)",
              }}
            >
              <span>{getAssetTypeLabel(t)}</span>
              <span style={{ display: "flex", gap: "0.4rem" }}>
                <button
                  type="button"
                  style={btn}
                  disabled={i === 0}
                  aria-label={`Move ${getAssetTypeLabel(t)} up`}
                  onClick={() => onMove(t, -1)}
                >
                  ↑
                </button>
                <button
                  type="button"
                  style={btn}
                  disabled={i === types.length - 1}
                  aria-label={`Move ${getAssetTypeLabel(t)} down`}
                  onClick={() => onMove(t, 1)}
                >
                  ↓
                </button>
              </span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export default function Portfolio() {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const [currency, setCurrency] = useDisplayCurrencyPreference();
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [aiFilter, setAiFilter] = useState(
    location.state?.aiFilterSpec ? { spec: location.state.aiFilterSpec, query: location.state.aiFilterQuery } : null,
  );
  // Per-asset-type account filter -- "Stocks" and "Mutual Funds" etc. each
  // get their own independent dropdown, since the same account name
  // rarely spans types (a brokerage doesn't also hold your real estate).
  // Keyed by asset type; an empty/missing value means "All accounts".
  const [accountFilters, setAccountFilters] = useState({});
  const [typeOrder, setTypeOrder] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem("portfolio-type-order") || "[]");
      return Array.isArray(saved) ? saved : [];
    } catch {
      return [];
    }
  });
  const saveTypeOrder = (order) => {
    setTypeOrder(order);
    try {
      localStorage.setItem("portfolio-type-order", JSON.stringify(order));
    } catch {
      /* storage can be blocked */
    }
  };
  // Which asset-type sections are open. Unset means closed.
  const [openTypes, setOpenTypes] = useState({});
  const [showBreakdown, setShowBreakdown] = useState(false);
  // "current" hides stocks that were fully sold; "all" shows them. The return figures count them either way.
  const [holdingView, setHoldingViewState] = useState(() => {
    try {
      return localStorage.getItem("portfolio-holding-view") === "all" ? "all" : "current";
    } catch {
      return "current";
    }
  });
  const setHoldingView = (v) => {
    setHoldingViewState(v);
    try {
      localStorage.setItem("portfolio-holding-view", v);
    } catch {
      /* storage can be blocked */
    }
  };
  const [searchParams, setSearchParams] = useSearchParams();
  // Names A to Z until a column is clicked.
  const sortParam = searchParams.get("sort");
  const sortKey = sortParam || "name";
  const dirParam = searchParams.get("dir");
  const sortDir = dirParam ? (dirParam === "asc" ? "asc" : "desc") : sortParam ? "desc" : "asc";

  function handleSort(key) {
    const next = new URLSearchParams(searchParams);
    if (sortKey === key) {
      next.set("dir", sortDir === "asc" ? "desc" : "asc");
    } else {
      next.set("sort", key);
      next.set("dir", "desc");
    }
    setSearchParams(next, { replace: true });
  }

  // Instant client-side filter over the already-fetched holdings — separate
  // from the AI-powered natural-language search above, which re-derives a
  // filter spec from a typed sentence. This just matches name/ticker/account
  // substrings as you type, debounced so it doesn't re-filter every
  // keystroke on a large portfolio.
  const [filterInput, setFilterInput] = useState("");
  const [filterText, setFilterText] = useState("");
  const filterTimer = useRef(null);
  function handleFilterChange(e) {
    const val = e.target.value;
    setFilterInput(val);
    clearTimeout(filterTimer.current);
    filterTimer.current = setTimeout(() => setFilterText(val), 200);
  }

  const { currentHouseholdId } = useHousehold();

  const {
    data: holdings,
    isLoading,
    isError,
    error,
    refetch,
  } = useQuery({
    queryKey: ["holdings", "summary", currency, currentHouseholdId],
    queryFn: () => fetchHoldings({ currency, summary: true, householdId: currentHouseholdId }),
    staleTime: 1000 * 30,
    placeholderData: keepPreviousData,
  });

  const deleteMutation = useMutation({
    mutationFn: deleteHolding,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["holdings"] });
      queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      setDeleteTarget(null);
    },
  });

  if (isLoading) return <PortfolioSkeleton />;
  if (isError) {
    return <ErrorState error={error instanceof ApiError ? error.message : "Failed to load portfolio"} onRetry={refetch} />;
  }

  const aiFiltered = aiFilter ? (holdings || []).filter((h) => matchesFilterSpec(h, aiFilter.spec)) : holdings || [];
  const needle = filterText.trim().toLowerCase();
  const filteredHoldings = needle
    ? aiFiltered.filter((h) => `${h.name} ${h.symbol || ""} ${h.account || ""}`.toLowerCase().includes(needle))
    : aiFiltered;

  const grouped = filteredHoldings.reduce((acc, h) => {
    (acc[h.assetType] = acc[h.assetType] || []).push(h);
    return acc;
  }, {});

  // The person's own section order (saved in this browser). Types they never placed keep the default order after the placed ones.
  const defaultOrder = ASSET_TYPE_OPTIONS.map((o) => o.value);
  const fullOrder = [...typeOrder.filter((t) => defaultOrder.includes(t)), ...defaultOrder.filter((t) => !typeOrder.includes(t))];
  const orderedTypes = fullOrder.filter((t) => grouped[t]?.length);
  const moveType = (type, delta) => {
    const visible = [...orderedTypes];
    const i = visible.indexOf(type);
    const j = i + delta;
    if (i < 0 || j < 0 || j >= visible.length) return;
    [visible[i], visible[j]] = [visible[j], visible[i]];
    const rest = fullOrder.filter((t) => !visible.includes(t));
    saveTypeOrder([...visible, ...rest]);
  };

  // Rollup by account and country — used in the summary totals panel.
  const byAccount = filteredHoldings.reduce((acc, h) => {
    const key = h.account || "—";
    acc[key] = (acc[key] || 0) + (h.displayValue || 0);
    return acc;
  }, {});
  const byCountry = filteredHoldings.reduce((acc, h) => {
    const key = h.country || "—";
    acc[key] = (acc[key] || 0) + (h.displayValue || 0);
    return acc;
  }, {});
  const accountEntries = Object.entries(byAccount).sort(([, a], [, b]) => b - a);
  const countryEntries = Object.entries(byCountry).sort(([, a], [, b]) => b - a);
  const portfolioTotal = filteredHoldings.reduce((sum, h) => sum + (h.displayValue || 0), 0);

  function exportToCsv() {
    const cols = [
      "Name",
      "Symbol",
      "Type",
      "Country",
      "Account",
      "Currency",
      "Quantity",
      `Avg Cost (${currency})`,
      `Cost Basis (${currency})`,
      `Current Price (${currency})`,
      `Value (${currency})`,
      "Gain %",
      "XIRR %",
      "Purchases",
    ];
    // One row per stock, as on screen: same-stock purchases are combined, other types stay as they are.
    const exportRows = [
      ...groupLots(filteredHoldings.filter((h) => isQuantityBased(h.assetType))),
      ...filteredHoldings.filter((h) => !isQuantityBased(h.assetType)),
    ];
    const rows = exportRows.map((h) => {
      const pct = gainPct(h);
      const avgCost = h.quantity > 0 ? h.displayCostBasis / h.quantity : "";
      const curPrice = h.quantity > 0 ? h.displayValue / h.quantity : "";
      return [
        h.name,
        h.symbol || "",
        getAssetTypeLabel(h.assetType),
        h.country || "",
        h.account || "",
        h.currency,
        isQuantityBased(h.assetType) ? h.quantity : "",
        avgCost !== "" ? avgCost.toFixed(4) : "",
        h.displayCostBasis?.toFixed(2) ?? "",
        curPrice !== "" ? curPrice.toFixed(4) : "",
        h.displayValue?.toFixed(2) ?? "",
        pct != null ? pct.toFixed(2) + "%" : "n/a",
        h.xirr != null ? (h.xirr * 100).toFixed(2) + "%" : "",
        h.lots ? h.lots.length : isQuantityBased(h.assetType) ? 1 : "",
      ]
        .map((v) => `"${String(v).replace(/"/g, '""')}"`)
        .join(",");
    });
    const csv = [cols.map((c) => `"${c}"`).join(","), ...rows].join("\n");
    const blob = new Blob([csv], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `portfolio-${todayISO()}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: "1.5rem",
          flexWrap: "wrap",
          gap: "1rem",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "1rem", flexWrap: "wrap" }}>
          <h1 style={{ fontSize: "2rem", fontWeight: 700, color: "var(--text)", letterSpacing: "-0.02em" }}>Portfolio</h1>
          <div
            style={{
              display: "inline-flex",
              gap: "0.25rem",
              background: "var(--card)",
              borderRadius: "999px",
              padding: "0.25rem",
              border: "1px solid var(--border)",
            }}
          >
            {CURRENCIES.map((cur) => (
              <button
                key={cur}
                onClick={() => setCurrency(cur)}
                style={{
                  border: "none",
                  borderRadius: "999px",
                  padding: "0.35rem 0.8rem",
                  fontSize: "0.8rem",
                  cursor: "pointer",
                  background: currency === cur ? "var(--primary)" : "transparent",
                  color: currency === cur ? "var(--text-inverse)" : "var(--text-secondary)",
                  fontWeight: currency === cur ? 600 : 500,
                }}
              >
                {cur}
              </button>
            ))}
          </div>
        </div>
        <div style={{ display: "flex", gap: "0.5rem" }}>
          <button
            onClick={exportToCsv}
            disabled={!filteredHoldings.length}
            style={{
              padding: "0.75rem 1.25rem",
              borderRadius: "var(--radius)",
              border: "1px solid var(--border)",
              background: "var(--card)",
              color: "var(--text)",
              cursor: filteredHoldings.length ? "pointer" : "not-allowed",
              fontWeight: 500,
              fontSize: "0.9375rem",
              opacity: filteredHoldings.length ? 1 : 0.5,
            }}
          >
            Export CSV
          </button>
          <button
            onClick={() => navigate("/add-holding")}
            style={{
              padding: "0.75rem 1.5rem",
              borderRadius: "var(--radius)",
              border: "none",
              background: "var(--primary)",
              color: "var(--text-inverse)",
              cursor: "pointer",
              fontWeight: 600,
              fontSize: "0.9375rem",
              boxShadow: "var(--shadow)",
            }}
          >
            + Add Holding
          </button>
        </div>
      </div>

      <PortfolioGains currency={currency} householdId={currentHouseholdId} holdings={holdings} />

      <ConfirmDeleteModal
        isOpen={!!deleteTarget}
        onConfirm={() => deleteMutation.mutate(deleteTarget.id)}
        onCancel={() => setDeleteTarget(null)}
        assetName={deleteTarget?.displayName}
      />

      {holdings && holdings.length > 0 && (
        <input
          type="text"
          value={filterInput}
          onChange={handleFilterChange}
          placeholder="Filter by name, ticker, or account..."
          aria-label="Filter holdings by name, ticker, or account"
          style={{
            width: "100%",
            maxWidth: "360px",
            marginBottom: "1.25rem",
            padding: "0.625rem 0.875rem",
            borderRadius: "var(--radius)",
            border: "1px solid var(--border)",
            background: "var(--card)",
            color: "var(--text)",
            fontSize: "0.875rem",
          }}
        />
      )}

      {aiFilter && (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "0.5rem",
            marginBottom: "1.25rem",
            padding: "0.5rem 0.875rem",
            borderRadius: "var(--radius)",
            background: "var(--primary-light)",
            border: "1px solid var(--border)",
            width: "fit-content",
          }}
        >
          <span style={{ fontSize: "0.8125rem", color: "var(--primary-dark)" }}>✨ Filtered by: "{aiFilter.query}"</span>
          <button
            onClick={() => setAiFilter(null)}
            style={{
              background: "none",
              border: "none",
              color: "var(--primary-dark)",
              cursor: "pointer",
              fontSize: "0.8125rem",
              fontWeight: 600,
              padding: 0,
            }}
          >
            Clear ×
          </button>
        </div>
      )}

      {orderedTypes.length === 0 && aiFilter ? (
        <EmptyState message={`No holdings match "${aiFilter.query}".`} />
      ) : orderedTypes.length === 0 && needle ? (
        <EmptyState message={`No holdings match "${filterInput}".`} />
      ) : orderedTypes.length === 0 && holdings && holdings.length > 0 ? (
        <EmptyState message="No holdings match the current filter." />
      ) : orderedTypes.length === 0 ? (
        <>
          <EmptyState
            message="No holdings yet. Add your first one!"
            action={
              <button
                onClick={() => navigate("/add-holding")}
                style={{
                  padding: "0.75rem 1.5rem",
                  borderRadius: "var(--radius)",
                  border: "none",
                  background: "var(--primary)",
                  color: "var(--text-inverse)",
                  cursor: "pointer",
                  fontWeight: 600,
                }}
              >
                Add Holding
              </button>
            }
          />
          <HoldingTypeGuide />
        </>
      ) : (
        <>
          <SectionOrderControl types={orderedTypes} onMove={moveType} />
          {orderedTypes.map((type) => {
            const typeHoldings = grouped[type];
            const accounts = [...new Set(typeHoldings.map((h) => h.account).filter(Boolean))].sort((a, b) =>
              a.localeCompare(b, undefined, { sensitivity: "base" }),
            );
            const selectedAccount = accountFilters[type] || "";
            const inAccount = selectedAccount ? typeHoldings.filter((h) => h.account === selectedAccount) : typeHoldings;
            const { current: currentHoldings, soldPositions } = isQuantityBased(type)
              ? splitCurrentAndSold(inAccount)
              : { current: inAccount, soldPositions: 0 };
            const displayedHoldings = holdingView === "current" ? currentHoldings : inAccount;
            const isOpen = openTypes[type] ?? false;
            const renameTarget = selectedAccount || (accounts.length === 1 ? accounts[0] : "");
            const { buyValue, gainAmount } = groupBuyValueAndGain(displayedHoldings);
            const totalValue = displayedHoldings.reduce((sum, h) => sum + (h.displayValue || 0), 0);

            return (
              <div key={type} style={{ marginBottom: "2rem" }}>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    flexWrap: "wrap",
                    gap: "0.75rem",
                    marginBottom: "0.75rem",
                  }}
                >
                  <h2 style={{ fontSize: "1.125rem", fontWeight: 700, color: "var(--text)", margin: 0 }}>
                    <button
                      type="button"
                      onClick={() => setOpenTypes({ ...openTypes, [type]: !isOpen })}
                      aria-expanded={isOpen}
                      aria-label={`${isOpen ? "Hide" : "Show"} ${getAssetTypeLabel(type)}`}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: "0.5rem",
                        background: "none",
                        border: "none",
                        padding: 0,
                        font: "inherit",
                        color: "inherit",
                        cursor: "pointer",
                      }}
                    >
                      <span aria-hidden="true" style={{ fontSize: "0.75rem" }}>
                        {isOpen ? "▼" : "▶"}
                      </span>
                      {getAssetTypeLabel(type)}
                    </button>
                  </h2>
                  {isQuantityBased(type) && (
                    <div role="group" aria-label="Show current or all holdings" style={{ display: "flex", gap: "0.25rem" }}>
                      {[
                        ["current", "Current"],
                        ["all", soldPositions > 0 ? `All (${soldPositions} sold)` : "All"],
                      ].map(([value, label]) => (
                        <button
                          key={value}
                          type="button"
                          onClick={() => setHoldingView(value)}
                          aria-pressed={holdingView === value}
                          style={{
                            padding: "0.35rem 0.75rem",
                            borderRadius: "var(--radius-sm)",
                            border: "1px solid var(--border)",
                            background: holdingView === value ? "var(--primary)" : "var(--card)",
                            color: holdingView === value ? "var(--text-inverse)" : "var(--text)",
                            fontSize: "0.8125rem",
                            cursor: "pointer",
                          }}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  )}
                  {renameTarget && (
                    <RenameAccount
                      key={renameTarget}
                      accountName={renameTarget}
                      householdId={currentHouseholdId}
                      onRenamed={(newName) => selectedAccount && setAccountFilters({ ...accountFilters, [type]: newName })}
                    />
                  )}
                  {accounts.length > 0 && (
                    <select
                      value={selectedAccount}
                      onChange={(e) => setAccountFilters({ ...accountFilters, [type]: e.target.value })}
                      aria-label={`Filter ${getAssetTypeLabel(type)} by account`}
                      style={{
                        padding: "0.4rem 0.75rem",
                        borderRadius: "var(--radius-sm)",
                        border: "1px solid var(--border)",
                        background: "var(--card)",
                        color: "var(--text)",
                        fontSize: "0.8125rem",
                      }}
                    >
                      <option value="">All accounts</option>
                      {accounts.map((a) => (
                        <option key={a} value={a}>
                          {a}
                        </option>
                      ))}
                    </select>
                  )}
                </div>

                {(accounts.length > 0 || displayedHoldings.length > 0) && (
                  <div
                    style={{
                      display: "flex",
                      gap: "1.5rem",
                      flexWrap: "wrap",
                      marginBottom: "0.75rem",
                      padding: "0.625rem 1rem",
                      background: "var(--bg-secondary)",
                      borderRadius: "var(--radius)",
                      fontSize: "0.8125rem",
                    }}
                  >
                    <span data-testid={`count-${type}`} style={{ color: "var(--text-secondary)" }}>
                      {type === "cash" ? "Accounts" : "Holdings"}{" "}
                      <strong style={{ color: "var(--text)", fontFamily: "var(--font-mono)" }}>{displayedHoldings.length}</strong>
                    </span>
                    {accounts.length > 1 && !selectedAccount && (
                      <span style={{ color: "var(--text-secondary)" }}>
                        {accounts.map((a) => `${a}: ${displayedHoldings.filter((h) => h.account === a).length}`).join(" · ")}
                      </span>
                    )}
                    <span style={{ color: "var(--text-secondary)" }}>
                      Total cost{" "}
                      <strong style={{ color: "var(--text)", fontFamily: "var(--font-mono)" }}>
                        {buyValue != null ? formatCurrencyForDisplay(buyValue, currency, { includeCode: false }) : "—"}
                      </strong>
                    </span>
                    <span style={{ color: "var(--text-secondary)" }}>
                      Current value{" "}
                      <strong style={{ color: "var(--text)", fontFamily: "var(--font-mono)" }}>
                        {formatCurrencyForDisplay(totalValue, currency, { includeCode: false })}
                      </strong>
                    </span>
                    <span style={{ color: "var(--text-secondary)" }}>
                      Profit/Loss{" "}
                      <strong
                        style={{
                          color: gainAmount == null ? "var(--text)" : gainAmount >= 0 ? "var(--success)" : "var(--danger)",
                          fontFamily: "var(--font-mono)",
                        }}
                      >
                        {gainAmount != null
                          ? `${gainAmount >= 0 ? "+" : ""}${formatCurrencyForDisplay(gainAmount, currency, { includeCode: false })}`
                          : "—"}
                      </strong>
                    </span>
                  </div>
                )}

                {isOpen && (
                  <Card>
                    <HoldingsTable
                      holdings={displayedHoldings}
                      xirrHoldings={inAccount}
                      assetType={type}
                      navigate={navigate}
                      onDelete={setDeleteTarget}
                      currency={currency}
                      sortKey={sortKey}
                      sortDir={sortDir}
                      onSort={handleSort}
                    />
                  </Card>
                )}
              </div>
            );
          })}
        </>
      )}

      {orderedTypes.length > 0 && (accountEntries.length > 1 || countryEntries.length > 1) && (
        <button
          type="button"
          aria-expanded={showBreakdown}
          onClick={() => setShowBreakdown((v) => !v)}
          style={{
            display: "flex",
            alignItems: "center",
            gap: "0.5rem",
            background: "transparent",
            border: "none",
            padding: 0,
            marginBottom: "1rem",
            cursor: "pointer",
            color: "var(--text)",
            fontSize: "1.25rem",
            fontWeight: 700,
          }}
        >
          <span aria-hidden="true">{showBreakdown ? "▾" : "▸"}</span> By account and country
        </button>
      )}

      {showBreakdown && orderedTypes.length > 0 && (accountEntries.length > 1 || countryEntries.length > 1) && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
            gap: "1rem",
            marginBottom: "1.5rem",
          }}
        >
          {accountEntries.length > 1 && (
            <div
              style={{
                background: "var(--card)",
                border: "1px solid var(--border)",
                borderRadius: "var(--radius-md)",
                padding: "0.875rem 1.25rem",
                fontSize: "0.8125rem",
              }}
            >
              <div style={{ fontWeight: 600, color: "var(--text)", marginBottom: "0.5rem" }}>By Account</div>
              {accountEntries.map(([acct, val]) => (
                <div
                  key={acct}
                  style={{ display: "flex", justifyContent: "space-between", padding: "0.2rem 0", color: "var(--text-secondary)" }}
                >
                  <span>{acct}</span>
                  <span style={{ fontFamily: "var(--font-mono)", color: "var(--text)" }}>
                    {formatCurrencyForDisplay(val, currency, { includeCode: false })}
                    {portfolioTotal > 0 && (
                      <span style={{ color: "var(--text-muted)", fontSize: "0.75rem", marginLeft: "0.35rem" }}>
                        {((val / portfolioTotal) * 100).toFixed(0)}%
                      </span>
                    )}
                  </span>
                </div>
              ))}
            </div>
          )}
          {countryEntries.length > 1 && (
            <div
              style={{
                background: "var(--card)",
                border: "1px solid var(--border)",
                borderRadius: "var(--radius-md)",
                padding: "0.875rem 1.25rem",
                fontSize: "0.8125rem",
              }}
            >
              <div style={{ fontWeight: 600, color: "var(--text)", marginBottom: "0.5rem" }}>By Country</div>
              {countryEntries.map(([cntry, val]) => (
                <div
                  key={cntry}
                  style={{ display: "flex", justifyContent: "space-between", padding: "0.2rem 0", color: "var(--text-secondary)" }}
                >
                  <span>{cntry}</span>
                  <span style={{ fontFamily: "var(--font-mono)", color: "var(--text)" }}>
                    {formatCurrencyForDisplay(val, currency, { includeCode: false })}
                    {portfolioTotal > 0 && (
                      <span style={{ color: "var(--text-muted)", fontSize: "0.75rem", marginLeft: "0.35rem" }}>
                        {((val / portfolioTotal) * 100).toFixed(0)}%
                      </span>
                    )}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      <RecentlyDeleted />
    </div>
  );
}
