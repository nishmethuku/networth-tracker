"""
Position and gain calculations for transaction-based holdings.

Mirrors services.py's role for the old single-row assets model, but works
off a holding's transaction ledger (quantity-based types: stock, mutual_fund,
crypto, commodity) or valuation history (everything else: real_estate,
fixed_deposit, ppf, epf, retirals, cash, loan, credit) instead of one frozen
buy price/quantity.
"""
import copy
import os
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, timedelta
from typing import Dict, List, Optional

from sqlalchemy import event
from sqlalchemy.orm import Session

from . import price_refresher, price_service
from .finance import xirr
from .models import Holding, HoldingTransaction, HoldingValuation, PriceHistory, db

QUANTITY_BASED_TYPES = ("stock", "mutual_fund", "crypto", "commodity")
VALUATION_BASED_TYPES = ("real_estate", "fixed_deposit", "ppf", "epf", "retirals", "cash", "loan", "credit")

# buy/sell change quantity and cost basis; dividend/interest are cash income
# that doesn't — a holding's share count and average cost are untouched by
# a dividend, but the amount still counts as real money received (folded
# into income_received below, and into XIRR/net-flow as a positive inflow).
#
# split and bonus change the share count but never the money put in. For a
# split the quantity field is the ratio (2 for a 2-for-1 split, 0.1 for a
# 1-for-10 reverse split); for a bonus it is the number of free shares
# received. Neither is a cash flow, and total cost stays exactly the same,
# so the average cost per share falls.
# XIRR is switched off for now: it is the heaviest calculation on every page load, and the
# free server (a tenth of a CPU) cannot keep up. Set XIRR_ENABLED=true to turn it back on.
XIRR_ENABLED = os.environ.get("XIRR_ENABLED", "").strip().lower() == "true"

# Most a page will wait for live prices before falling back to stored ones.
LIVE_PRICE_BUDGET_SECONDS = 10
# Prices do not need to be real time. A price stored within this many days (1 = today's) is used as is,
# and only older (or missing) ones are looked up live and saved again. This keeps the free server
# from doing price lookups on every page load.
PRICE_REFRESH_DAYS = int(os.environ.get("PRICE_REFRESH_DAYS", "1"))

TRANSACTION_TYPES = ("buy", "sell", "dividend", "interest", "split", "bonus")
SHARE_CHANGE_TYPES = ("split", "bonus")
INCOME_TRANSACTION_TYPES = ("dividend", "interest")


def compute_position(transactions: List[HoldingTransaction]) -> Dict:
    """
    Walk a holding's transactions in date order using the average cost
    method: each buy updates the running average cost; each sell reduces
    quantity and books realized gain against the average cost at the time
    of sale (average cost itself doesn't change on a sell). Dividend/
    interest transactions don't touch quantity or cost basis at all — they
    just accumulate into income_received, a separate figure from capital
    gains.
    """
    quantity = 0.0
    total_cost = 0.0
    realized_gain = 0.0
    income_received = 0.0
    realized_events = []  # [{date, amount}] — one per sell, for tax-year bucketing

    for t in sorted(transactions, key=lambda t: (t.transaction_date, t.id or 0)):
        if t.transaction_type == "buy":
            quantity += t.quantity
            total_cost += t.quantity * t.price_per_unit + t.fees
        elif t.transaction_type == "sell":
            avg_cost = (total_cost / quantity) if quantity > 0 else 0.0
            sell_qty = min(t.quantity, quantity)  # guard against bad data over-selling
            event_gain = (t.price_per_unit - avg_cost) * sell_qty - t.fees
            realized_gain += event_gain
            realized_events.append({"date": t.transaction_date, "amount": event_gain, "quantity": sell_qty})
            total_cost -= avg_cost * sell_qty
            quantity -= sell_qty
        elif t.transaction_type == "split":
            if t.quantity > 0:
                quantity *= t.quantity
        elif t.transaction_type == "bonus":
            quantity += t.quantity
        elif t.transaction_type in INCOME_TRANSACTION_TYPES:
            income_received += t.quantity * t.price_per_unit - t.fees

    avg_cost = (total_cost / quantity) if quantity > 0 else 0.0

    return {
        "quantity": quantity,
        "realized_events": realized_events,
        "avg_cost": avg_cost,
        "cost_basis": total_cost,
        "realized_gain": realized_gain,
        "income_received": income_received,
    }


def sells_more_than_held(transactions: List[HoldingTransaction]) -> bool:
    """True when, walking the ledger in date order, any sell is larger than what was held at that
    point. compute_position quietly clamps such a sell, which hides a typo like 999 instead of 9."""
    quantity = 0.0
    for t in sorted(transactions, key=lambda t: (t.transaction_date, t.id or 0)):
        if t.transaction_type == "buy":
            quantity += t.quantity
        elif t.transaction_type == "sell":
            if t.quantity > quantity + 1e-9:
                return True
            quantity -= t.quantity
        elif t.transaction_type == "split":
            if t.quantity > 0:
                quantity *= t.quantity
        elif t.transaction_type == "bonus":
            quantity += t.quantity
    return False


def _transaction_cash_flows(transactions: List[HoldingTransaction]):
    """Every transaction as a dated, signed cash flow for XIRR: a buy is
    money leaving the investor (negative); a sell or a dividend/interest
    payout is money coming back (positive) — a dividend is a real return
    just as much as a sale is, so XIRR should reflect it."""
    flows = []
    for t in transactions:
        if t.transaction_type in SHARE_CHANGE_TYPES:
            continue  # no money moves on a split or bonus
        amount = t.quantity * t.price_per_unit + (t.fees if t.transaction_type == "buy" else -t.fees)
        flows.append((t.transaction_date, -amount if t.transaction_type == "buy" else amount))
    return flows


def calculate_holding_metrics(
    holding: Holding,
    transactions: List[HoldingTransaction],
    current_price: Optional[float] = None,
) -> Dict:
    """
    Full metrics for a quantity-based holding (stock/mutual_fund/crypto/commodity).
    current_price: live price per unit in the holding's native currency; if None,
    falls back to avg_cost (current_value == cost_basis, zero unrealized gain) —
    same "don't fetch live prices on every request" tradeoff as the old model.
    """
    position = compute_position(transactions)
    quantity = position["quantity"]
    avg_cost = position["avg_cost"]
    price = current_price if current_price is not None else avg_cost

    current_value = quantity * price
    unrealized_gain = (price - avg_cost) * quantity if quantity > 0 else 0.0

    cash_flows = _transaction_cash_flows(transactions)
    if quantity > 0:
        cash_flows.append((date.today(), current_value))

    # Skip XIRR for positions held less than 30 days — annualizing a 1%
    # two-day gain into ~1800% is technically correct but misleading.
    holding_period_days = (date.today() - cash_flows[0][0]).days if cash_flows else 0
    holding_xirr = xirr(cash_flows) if XIRR_ENABLED and holding_period_days >= 30 else None

    return {
        "quantity": quantity,
        "avg_cost": avg_cost,
        "cost_basis": position["cost_basis"],
        "current_price": price,
        "current_value": current_value,
        "realized_gain": position["realized_gain"],
        "unrealized_gain": unrealized_gain,
        "total_gain": position["realized_gain"] + unrealized_gain,
        "income_received": position["income_received"],
        "xirr": holding_xirr,
    }


def valuation_order(v: HoldingValuation):
    """Oldest-to-newest order of balance entries. Several can share a date (a card payment and a
    transfer on the same day), so ties go to the one recorded last; without this the 'latest balance'
    depended on database row order and a second same-day debit started from a stale balance."""
    return (v.valuation_date, v.id or 0)


def calculate_valuation_metrics(holding: Holding, valuations: List[HoldingValuation]) -> Dict:
    """
    Metrics for a non-tradeable holding (real_estate/fixed_deposit/ppf/epf/
    retirals/cash/loan/credit): current value is the latest valuation entry;
    gain is the change since the first entry. Loans are stored as positive
    debt amounts and returned negative so they subtract correctly from net
    worth (matches the old assets model). Credit — money owed to you, the
    mirror of a loan — keeps the default positive sign, same as any asset.
    """
    if not valuations:
        return {"current_value": 0.0, "first_value": 0.0, "gain": 0.0, "history": []}

    ordered = sorted(valuations, key=valuation_order)
    first_value = ordered[0].value
    current_value = ordered[-1].value
    sign = -1 if holding.asset_type == "loan" else 1

    return {
        "current_value": current_value * sign,
        "first_value": first_value * sign,
        "gain": (current_value - first_value) * sign,
        "history": [
            {"date": v.valuation_date.isoformat(), "value": v.value * sign, "notes": v.notes}
            for v in ordered
        ],
    }


def build_funding_valuation(
    source_holding: Holding,
    existing_valuations: List[HoldingValuation],
    amount: float,
    amount_currency: str,
    on_date: date,
    acting_user_id,
    notes: str = "Money taken out of this account",
    require_funds: bool = False,
    apply_to_current: bool = False,
) -> HoldingValuation:
    """
    Build (uncommitted) the valuation entry that records spending money out
    of a cash holding to fund a purchase elsewhere — e.g. paying for a gold
    purchase out of a bank account. Restricted to "cash" specifically (not
    valuation-based holdings generally): reducing a real_estate/loan/retiral
    valuation the same way wouldn't mean "money was spent from it", so
    letting those through would produce a number that looks like a data
    point but means something else.
    """
    if source_holding.asset_type != "cash":
        raise ValueError("Funding source must be a cash holding")
    if not existing_valuations:
        raise ValueError("This cash holding has no recorded balance yet")

    # The balance as of just before on_date, not simply the latest
    # valuation overall -- those aren't the same thing when on_date is
    # backdated relative to already-recorded history (e.g. a CSV import
    # whose rows aren't in chronological order, or a re-import that adds
    # an older transaction after newer ones already exist for this
    # account). Using the globally-latest balance as the baseline for an
    # earlier transaction produces a nonsensical historical value -- the
    # deduction gets computed from a balance that, chronologically,
    # didn't exist yet. Falls back to 0 when every recorded valuation is
    # *later* than on_date (nothing known yet at that point), matching
    # the same "seed a new account at 0" convention used when the account
    # itself doesn't exist yet (see smart_import_service.py).
    converted_amount = price_service.convert(amount, amount_currency, source_holding.currency)
    event_date = on_date
    if apply_to_current:
        # A live entry (an expense, a buy, a transfer logged in the app) is dated when it happened.
        # It is recorded on that date, and every balance recorded after it moves by the same amount,
        # so a backdated entry changes the balance the account shows now and the history stays in step.
        # A date before the account's first balance is recorded on that first day.
        current_balance = max(existing_valuations, key=valuation_order).value
        on_date = max(on_date, min(v.valuation_date for v in existing_valuations))
        baseline = max((v for v in existing_valuations if v.valuation_date <= on_date), key=valuation_order).value
        if require_funds and converted_amount > current_balance + 0.005:
            raise ValueError(
                f"Not enough in {source_holding.name}: it holds {current_balance:,.2f} {source_holding.currency} "
                f"and this needs {converted_amount:,.2f}. Check the amount, or update the balance first."
            )
        for v in existing_valuations:
            if v.valuation_date > on_date:
                v.value = v.value - converted_amount
        made = HoldingValuation(
            holding_id=source_holding.id,
            user_id=acting_user_id,
            valuation_date=on_date,
            event_date=event_date,
            value=baseline - converted_amount,
            currency=source_holding.currency,
            notes=notes,
        )
        made.balance_now = current_balance - converted_amount
        return made

    prior = [v for v in existing_valuations if v.valuation_date <= on_date]
    baseline = max(prior, key=valuation_order).value if prior else 0.0
    if require_funds and converted_amount > baseline + 0.005:
        raise ValueError(
            f"Not enough in {source_holding.name}: it holds {baseline:,.2f} {source_holding.currency} "
            f"and this needs {converted_amount:,.2f}. Check the amount, or update the balance first."
        )

    return HoldingValuation(
        holding_id=source_holding.id,
        user_id=acting_user_id,
        valuation_date=on_date,
        event_date=event_date,
        value=baseline - converted_amount,
        currency=source_holding.currency,
        notes=notes,
    )


def build_deposit_valuation(
    target_holding: Holding,
    existing_valuations: List[HoldingValuation],
    amount: float,
    amount_currency: str,
    on_date: date,
    acting_user_id,
    notes: str = "Deposited from income",
    apply_to_current: bool = False,
) -> HoldingValuation:
    """
    Build (uncommitted) the valuation entry that records money being
    deposited into a cash holding — e.g. logging a paycheck in Budget with
    a "Deposit into" account, or a stock sale's proceeds landing back in
    the account that originally funded it (see smart_import_service.py,
    which passes a different `notes` for that case rather than the
    default income-flavored one). The mirror of build_funding_valuation
    (money OUT of a cash holding); this is money IN. Same "cash"
    restriction and same reasoning. Unlike funding, an empty valuation
    history isn't an error here — you can't spend from a balance that
    doesn't exist yet, but depositing into a brand-new cash holding is
    fine; it just starts from 0.
    """
    if target_holding.asset_type != "cash":
        raise ValueError("Deposit target must be a cash holding")

    # Same "balance as of on_date, not the latest overall" reasoning as
    # build_funding_valuation above.
    converted_amount = price_service.convert(amount, amount_currency, target_holding.currency)
    event_date = on_date
    balance_now = None
    if apply_to_current and existing_valuations:
        # Same rule as build_funding_valuation: recorded on its own date, later balances move with it.
        balance_now = max(existing_valuations, key=valuation_order).value + converted_amount
        on_date = max(on_date, min(v.valuation_date for v in existing_valuations))
        starting_value = max((v for v in existing_valuations if v.valuation_date <= on_date), key=valuation_order).value
        for v in existing_valuations:
            if v.valuation_date > on_date:
                v.value = v.value + converted_amount
    else:
        prior = [v for v in existing_valuations if v.valuation_date <= on_date]
        starting_value = max(prior, key=valuation_order).value if prior else 0.0

    made = HoldingValuation(
        holding_id=target_holding.id,
        user_id=acting_user_id,
        valuation_date=on_date,
        event_date=event_date,
        value=starting_value + converted_amount,
        currency=target_holding.currency,
        notes=notes,
    )
    made.balance_now = balance_now
    return made


def get_holding_metrics(
    holding: Holding,
    transactions: Optional[List[HoldingTransaction]] = None,
    valuations: Optional[List[HoldingValuation]] = None,
    current_price: Optional[float] = None,
) -> Dict:
    """Dispatches to the right metric calculation based on asset_type."""
    if holding.asset_type in QUANTITY_BASED_TYPES:
        return calculate_holding_metrics(holding, transactions or [], current_price=current_price)
    return calculate_valuation_metrics(holding, valuations or [])


def portfolio_xirr(
    all_transactions: List[HoldingTransaction], total_current_value: float, display_currency: str = "USD"
) -> Optional[float]:
    """
    Portfolio-wide XIRR across every buy/sell transaction for all quantity-based
    holdings, treating the sum of their current values as one final cash flow
    today. Scoped to tradeable holdings — XIRR isn't a meaningful metric for
    cash balances or loans, which don't have purchase/sale cash flows.

    total_current_value is already converted to display_currency by the
    caller (it's the sum of display_value across holdings); each
    transaction's own cash flow is converted here too, using its own
    currency, before being combined with that ending value -- transactions
    can span holdings in different currencies, and without this, a
    portfolio mixing e.g. USD and INR holdings would combine unconverted
    native-currency buy/sell amounts with a converted ending value, which
    produces a meaningless XIRR (a real 20% gain rendering as -98%, in one
    observed case with a single INR holding on a USD dashboard).
    """
    if not XIRR_ENABLED:
        return None
    # Convert each flow with its own transaction's currency. Splits and bonuses carry no cash, so
    # pairing the flows with the transactions by position would shift every currency after one.
    cash_flows = []
    for tx in all_transactions:
        for flow_date, amount in _transaction_cash_flows([tx]):
            cash_flows.append((flow_date, price_service.convert(amount, tx.currency, display_currency)))
    if total_current_value > 0:
        cash_flows.append((date.today(), total_current_value))
    return xirr(cash_flows)



_saved_live_prices = set()


def _remember_live_prices(price_cache):
    """Save today's live prices so the "prices as of" note and the nightly job see them.

    Live lookups only ever lived in memory, so the stored-price date froze whenever the
    historical lookups failed. Runs on the request thread (the lookups themselves run in
    worker threads without a database session), saves each symbol at most once a day per
    process, and never lets a storage problem break the page.
    """
    today = date.today()
    pending = {}
    for (asset_type, symbol, currency), price in price_cache.items():
        if not price or price <= 0 or asset_type not in ("stock", "mutual_fund", "crypto"):
            continue
        key = (asset_type, symbol, today, currency)
        if key not in _saved_live_prices:
            pending[key] = price
    if not pending:
        return
    try:
        price_service.cache_prices_bulk(
            [(asset_type, symbol, day, price, currency, "live") for (asset_type, symbol, day, currency), price in pending.items()]
        )
        _saved_live_prices.update(pending)
    except Exception:
        db.session.rollback()

def _past_prices(candidates, cutoff):
    """{(asset_type, symbol, currency): price on `cutoff`} for the dashboard movers.

    One query reads every stored price, the ones missing are fetched in parallel (within the
    same time budget as live prices), and the fetched ones are saved in one batch. Looking them
    up one at a time cost a query and a slow network call per stock on the first dashboard
    load of each day.
    """
    keys = {(h["asset_type"], h["symbol"], h["currency"]) for h in candidates if h["asset_type"] != "commodity"}
    prices = {}
    if not keys:
        return prices
    try:
        rows = PriceHistory.query.filter(
            PriceHistory.symbol.in_({k[1] for k in keys}), PriceHistory.price_date == cutoff
        ).all()
    except Exception:
        db.session.rollback()
        rows = []
    stored = {(r.asset_type, r.symbol, r.currency): r.price for r in rows}
    missing = []
    for key in keys:
        if key in stored:
            prices[key] = stored[key]
        elif not price_service._recently_missed((key[0], key[1], cutoff, key[2])):
            missing.append(key)
    if not missing:
        return prices

    pool = ThreadPoolExecutor(max_workers=min(8, len(missing)))
    futures = {pool.submit(price_service.fetch_historical_price_uncached, k[0], k[1], cutoff, k[2]): k for k in missing}
    wait(list(futures), timeout=LIVE_PRICE_BUDGET_SECONDS)
    pool.shutdown(wait=False, cancel_futures=True)
    to_save = []
    for future, key in futures.items():
        if not future.done() or future.exception():
            continue  # not back in time: leave it for the next load
        price, source = future.result()
        if price is not None and price > 0:
            prices[key] = price
            to_save.append((key[0], key[1], cutoff, price, key[2], source))
        else:
            price_service.remember_miss((key[0], key[1], cutoff, key[2]))
    try:
        price_service.cache_prices_bulk(to_save)
    except Exception:
        db.session.rollback()
    return prices


def _skip_keys_the_refresher_tried(price_cache, quantity_keys):
    """The background refresher already tried these a moment ago (a dead ticker, or a price it saved
    under another date), so the page does not wait on the web for them again: it uses the newest
    price saved in the last week, or none. Returns the keys that still need a live lookup."""
    tried = [k for k in quantity_keys if price_refresher.recently_attempted(k)]
    if not tried:
        return quantity_keys
    price_cache.update(_latest_stored_prices(tried))
    for k in tried:
        price_cache.setdefault(k, None)
    return [k for k in quantity_keys if k not in tried]


def _latest_stored_prices(keys, days=7):
    """Newest saved price per (asset_type, symbol, currency) within the last `days` days."""
    if not keys:
        return {}
    cutoff = date.today() - timedelta(days=days)
    try:
        rows = (
            PriceHistory.query.filter(PriceHistory.symbol.in_(list({k[1] for k in keys})), PriceHistory.price_date >= cutoff)
            .order_by(PriceHistory.price_date.asc())
            .all()
        )
    except Exception:
        db.session.rollback()
        return {}
    wanted = set(keys)
    found = {}
    for r in rows:
        key = (r.asset_type, r.symbol, r.currency)
        if key in wanted and r.price and r.price > 0:
            found[key] = r.price
    return found


def _recent_stored_prices(keys):
    """Latest stored price per (asset_type, symbol, currency) that is within the last PRICE_REFRESH_DAYS days."""
    if not keys or PRICE_REFRESH_DAYS <= 0:
        return {}
    cutoff = date.today() - timedelta(days=PRICE_REFRESH_DAYS - 1)
    symbols = list({k[1] for k in keys})
    try:
        rows = (
            PriceHistory.query.filter(PriceHistory.symbol.in_(symbols), PriceHistory.price_date >= cutoff)
            .order_by(PriceHistory.price_date.asc())
            .all()
        )
    except Exception:
        db.session.rollback()
        return {}
    wanted = set(keys)
    found = {}
    for r in rows:  # ascending, so the newest row for each key wins
        key = (r.asset_type, r.symbol, r.currency)
        if key in wanted and r.price and r.price > 0:
            found[key] = r.price
    return found


# A page load fires several requests (dashboard, holdings, income, analytics) that each rebuild the
# same per-holding numbers, which on the free server's tenth of a CPU is what makes pages slow.
# The finished result is kept for a short time and reused. Any database commit (a new purchase, an
# edit, a price refresh) bumps a counter that makes the saved result unusable at once, so a change
# always shows right away. Single worker process, so one in-process copy is consistent.
_METRICS_TTL_SECONDS = 60
_METRICS_MAX_ENTRIES = 64
_metrics_cache: Dict[tuple, tuple] = {}
_metrics_lock = threading.Lock()
_data_version = 0


def _bump_data_version(_session=None):
    global _data_version
    with _metrics_lock:
        _data_version += 1
        _metrics_cache.clear()


event.listen(Session, "after_commit", _bump_data_version)


def list_holdings_with_metrics(holdings: List[Holding], display_currency: str = "USD") -> List[Dict]:
    key = (tuple(sorted(h.id for h in holdings)), display_currency)
    now = time.monotonic()
    with _metrics_lock:
        hit = _metrics_cache.get(key)
        version = _data_version
    if hit and hit[0] == version and now - hit[1] < _METRICS_TTL_SECONDS:
        # Same order as the holdings passed in, copied so callers can change their copy freely.
        by_id = {r["id"]: r for r in hit[2]}
        if all(h.id in by_id for h in holdings):
            return [copy.deepcopy(by_id[h.id]) for h in holdings]
    results = _list_holdings_with_metrics_uncached(holdings, display_currency)
    with _metrics_lock:
        if version == _data_version and all("id" in r for r in results):
            if len(_metrics_cache) >= _METRICS_MAX_ENTRIES:
                _metrics_cache.clear()
            _metrics_cache[key] = (version, now, copy.deepcopy(results))
    return results


def _list_holdings_with_metrics_uncached(holdings: List[Holding], display_currency: str = "USD") -> List[Dict]:
    """
    Attach live-priced metrics to each holding (in its native currency) plus
    a display_value converted to display_currency. Fetches each unique
    (asset_type, symbol) price only once even if several holdings share it,
    to avoid redundant external API calls when listing a whole portfolio.

    The price fetches themselves run in parallel (get_current_price is pure
    network I/O against an in-memory cache — no DB access, so this is safe
    without touching Flask's app/request context) rather than one at a time:
    a portfolio with several holdings whose prices aren't warm in the 5-min
    in-memory cache was previously waiting on N sequential external calls in
    a row, which is the single biggest source of a slow dashboard/portfolio
    load, especially when NSE's flaky fallback chain has to fail through a
    couple of sources per symbol before landing on Yahoo.

    Transactions and valuations are likewise fetched in two bulk `IN`
    queries up front rather than one query per holding in the loop below —
    a portfolio of N holdings previously issued N queries here alone
    (on top of the dashboard/summary routes' own queries), scaling with
    portfolio size for no reason: every holding's full history was always
    going to be read regardless of how many other holdings exist.
    """
    quantity_keys = list({(h.asset_type, h.symbol, h.currency) for h in holdings if h.asset_type in QUANTITY_BASED_TYPES})

    price_cache: Dict[tuple, Optional[float]] = _recent_stored_prices(quantity_keys)
    quantity_keys = [k for k in quantity_keys if k not in price_cache]
    quantity_keys = _skip_keys_the_refresher_tried(price_cache, quantity_keys)
    if quantity_keys:
        # Live lookups get a hard time budget. On the free server a portfolio with many symbols
        # that never resolve could keep a page waiting for minutes. Anything not back in time is
        # treated as "no live price" (the holding falls back to its stored price) and the lookup
        # keeps running in the background, so the next load finds it in the cache.
        pool = ThreadPoolExecutor(max_workers=min(8, len(quantity_keys)))
        futures = [pool.submit(price_service.get_current_price, k[0], k[1], k[2]) for k in quantity_keys]
        wait(futures, timeout=LIVE_PRICE_BUDGET_SECONDS)
        pool.shutdown(wait=False)
        fetched = [f.result() if f.done() and not f.exception() else None for f in futures]
        # Keyed on the full (asset_type, symbol, currency) triple, not just
        # (asset_type, symbol) -- get_current_price returns crypto/commodity
        # prices *in the requested currency*, so a 2-tuple key collapsed two
        # holdings of the same symbol in different currencies (e.g. one BTC
        # holding in USD, another in INR) onto one arbitrary price, off by
        # the exchange rate (~85x for USD/INR).
        live_prices = dict(zip(quantity_keys, fetched))
        _remember_live_prices(live_prices)
        price_cache.update(live_prices)

    quantity_holding_ids = [h.id for h in holdings if h.asset_type in QUANTITY_BASED_TYPES]
    valuation_holding_ids = [h.id for h in holdings if h.asset_type not in QUANTITY_BASED_TYPES]

    transactions_by_holding: Dict[int, List[HoldingTransaction]] = defaultdict(list)
    if quantity_holding_ids:
        for tx in HoldingTransaction.query.filter(
            HoldingTransaction.holding_id.in_(quantity_holding_ids),
            HoldingTransaction.deleted_at.is_(None),
        ).all():
            transactions_by_holding[tx.holding_id].append(tx)

    valuations_by_holding: Dict[int, List[HoldingValuation]] = defaultdict(list)
    if valuation_holding_ids:
        for val in HoldingValuation.query.filter(HoldingValuation.holding_id.in_(valuation_holding_ids)).all():
            valuations_by_holding[val.holding_id].append(val)

    results = []
    for h in holdings:
        if h.asset_type in QUANTITY_BASED_TYPES:
            transactions = transactions_by_holding.get(h.id, [])
            metrics = calculate_holding_metrics(
                h, transactions, current_price=price_cache.get((h.asset_type, h.symbol, h.currency))
            )
            # Dated buy/sell flows in the display currency, so the app can pool several lots of the
            # same stock and compute one true XIRR over all of their purchase dates.
            metrics["cash_flows"] = [
                [flow_date.isoformat(), price_service.convert(amount, h.currency, display_currency)]
                for flow_date, amount in _transaction_cash_flows(transactions)
            ]
        else:
            valuations = valuations_by_holding.get(h.id, [])
            metrics = calculate_valuation_metrics(h, valuations)

        metrics["display_value"] = price_service.convert(metrics["current_value"], h.currency, display_currency)
        if metrics.get("income_received") is not None:
            metrics["display_income_received"] = price_service.convert(metrics["income_received"], h.currency, display_currency)
        # realized_gain/unrealized_gain stay in the holding's own currency
        # for per-holding display (HoldingDetail shows them alongside that
        # holding's own currency symbol) — these display_* twins are for
        # portfolio-wide aggregation, where summing raw native-currency
        # figures across e.g. USD and INR holdings would silently add
        # mismatched currencies together.
        if metrics.get("realized_gain") is not None:
            metrics["display_realized_gain"] = price_service.convert(metrics["realized_gain"], h.currency, display_currency)
        if metrics.get("unrealized_gain") is not None:
            metrics["display_unrealized_gain"] = price_service.convert(metrics["unrealized_gain"], h.currency, display_currency)
        # Same reasoning as display_realized_gain/display_unrealized_gain
        # above: cost_basis (quantity-based) and first_value (valuation-
        # based) are both "what this holding was originally worth," in its
        # own currency — a converted twin lets callers sum "buy value"
        # across holdings in different currencies (e.g. an account-level or
        # portfolio-wide aggregate) without mixing currencies.
        if metrics.get("cost_basis") is not None:
            metrics["display_cost_basis"] = price_service.convert(metrics["cost_basis"], h.currency, display_currency)
        if metrics.get("first_value") is not None:
            metrics["display_first_value"] = price_service.convert(metrics["first_value"], h.currency, display_currency)
        # display_total_gain/display_gain: a converted twin of total_gain
        # (quantity-based) / gain (valuation-based), the same reasoning as
        # display_realized_gain etc. above -- built from the already-
        # converted parts rather than a separate convert() call, since
        # that's mathematically identical (conversion is linear) and
        # avoids a redundant lookup.
        if metrics.get("total_gain") is not None:
            metrics["display_total_gain"] = metrics.get("display_realized_gain", 0.0) + metrics.get("display_unrealized_gain", 0.0)
        if metrics.get("gain") is not None:
            metrics["display_gain"] = metrics["display_value"] - metrics.get("display_first_value", 0.0)
        results.append({**h.to_dict(), **metrics})

    return results


# Fields the Portfolio list view / dashboard aggregation actually use.
# Everything else (notes, institution, interest_rate, maturity_date,
# timestamps, is_private, status) is only needed on the holding detail page,
# which fetches a single holding via GET /holdings/:id — never trimmed.
SUMMARY_FIELDS = (
    "id", "household_id", "asset_type", "symbol", "name", "country", "account", "currency",
    "quantity", "avg_cost", "current_price", "current_value", "display_value",
    "realized_gain", "unrealized_gain", "display_realized_gain", "display_unrealized_gain",
    "total_gain", "display_total_gain", "xirr", "income_received", "display_income_received",
    "first_value", "gain", "display_gain", "cost_basis", "display_cost_basis", "display_first_value",
    "cash_flows",
)


def to_summary(holding_dict: Dict) -> Dict:
    return {k: holding_dict.get(k) for k in SUMMARY_FIELDS}


def build_dashboard(
    holdings_with_metrics: List[Dict],
    holdings_by_id: Dict[int, Holding],
    display_currency: str = "USD",
    all_transactions: Optional[List[HoldingTransaction]] = None,
    total_liabilities: float = 0.0,
) -> Dict:
    """
    Aggregate metrics already computed by list_holdings_with_metrics into the
    dashboard payload: total net worth, allocation by type/country/currency,
    top gainers/losers this month, and realized vs unrealized summary.

    all_transactions (every buy/sell across the caller's quantity-based
    holdings) is optional so existing callers/tests that don't need the
    headline portfolio_xirr figure don't have to fetch and pass it.

    total_liabilities (already converted to display_currency by the caller)
    is subtracted from total assets to get true net worth. allocation_by_*
    stays asset-only — allocation is about how assets are split, not debt —
    so callers computing a percentage from it (e.g. rebalance plans) should
    divide by total_assets, not total_net_worth.
    """
    total_assets = sum(h["display_value"] for h in holdings_with_metrics)
    total_net_worth = total_assets - total_liabilities

    allocation_by_type: Dict[str, float] = {}
    allocation_by_country: Dict[str, float] = {}
    allocation_by_currency: Dict[str, float] = {}
    total_realized = 0.0
    total_unrealized = 0.0
    total_income_received = 0.0

    movers = []
    cutoff = date.today() - timedelta(days=30)

    mover_candidates = []
    for h in holdings_with_metrics:
        allocation_by_type[h["asset_type"]] = allocation_by_type.get(h["asset_type"], 0.0) + h["display_value"]
        allocation_by_country[h["country"]] = allocation_by_country.get(h["country"], 0.0) + h["display_value"]
        allocation_by_currency[h["currency"]] = allocation_by_currency.get(h["currency"], 0.0) + h["display_value"]

        if h["asset_type"] in QUANTITY_BASED_TYPES:
            total_realized += h.get("display_realized_gain") or 0.0
            total_unrealized += h.get("display_unrealized_gain") or 0.0
            total_income_received += h.get("display_income_received") or 0.0
            holding = holdings_by_id.get(h["id"])
            if holding and h.get("quantity", 0) > 0:
                mover_candidates.append(h)

    # Best-effort "this month" mover — each candidate needs its own
    # historical-price lookup (external call on any day that price isn't
    # already DB-cached), so this is capped to the largest positions by
    # value rather than run for every holding: an uncapped loop here is
    # the single biggest lever on dashboard load time for a portfolio
    # with more than a handful of holdings.
    MAX_MOVER_LOOKUPS = 15
    mover_candidates.sort(key=lambda h: h["display_value"], reverse=True)
    top_candidates = mover_candidates[:MAX_MOVER_LOOKUPS]
    past_prices = _past_prices(top_candidates, cutoff)
    for h in top_candidates:
        past_price = past_prices.get((h["asset_type"], h["symbol"], h["currency"]))
        if past_price and past_price > 0 and h.get("current_price"):
            pct_change = ((h["current_price"] - past_price) / past_price) * 100.0
            movers.append({
                "id": h["id"],
                "name": h["name"],
                "symbol": h["symbol"],
                "asset_type": h["asset_type"],
                "change_pct": round(pct_change, 2),
                "current_value": h["display_value"],
            })

    # One row per stock: the same stock held in two accounts (or twice by mistake) has the same price
    # change, so it showed up two or more times in the gainers or losers list. Values are added up.
    merged: Dict[tuple, dict] = {}
    for m in movers:
        key = (m["asset_type"], (m["symbol"] or m["name"] or "").upper())
        if key in merged:
            merged[key]["current_value"] += m["current_value"]
        else:
            merged[key] = dict(m)
    movers = list(merged.values())
    movers.sort(key=lambda m: m["change_pct"], reverse=True)
    # Split by sign before taking top-5s: previously top_gainers was just
    # movers[:5] regardless of sign, so a portfolio with 5 or fewer movers
    # that were all *down* still showed them all under "Top Gainers" with
    # "Top Losers" empty, and portfolios with 6-9 movers had overlapping
    # entries in both lists (movers[-5:] can include indices already in
    # movers[:5]).
    gainers = [m for m in movers if m["change_pct"] > 0]
    losers = [m for m in movers if m["change_pct"] < 0]

    overall_xirr = None
    if all_transactions:
        # Exclude near-zero cost basis holdings (< 100 in native currency) —
        # a single test-share bought for ₹20 has an astronomical unrealised
        # return that drowns out the real portfolio XIRR. Mirrors the
        # frontend's MIN_MEANINGFUL_COST_BASIS = 100 threshold.
        # Measured on what was ever bought, not on what is still held: a stock that was
        # fully sold has a current cost basis of 0, but its gains and losses still belong
        # in the portfolio's overall return.
        bought_by_holding: Dict[int, float] = {}
        for t in all_transactions:
            if t.transaction_type == "buy":
                bought_by_holding[t.holding_id] = bought_by_holding.get(t.holding_id, 0.0) + t.quantity * t.price_per_unit
        meaningful_ids = {
            h["id"] for h in holdings_with_metrics
            if h["asset_type"] in QUANTITY_BASED_TYPES
            and bought_by_holding.get(h["id"], 0.0) >= 100
        }
        meaningful_txns = [t for t in all_transactions if t.holding_id in meaningful_ids]
        tradeable_value = sum(
            h["display_value"] for h in holdings_with_metrics
            if h["asset_type"] in QUANTITY_BASED_TYPES and h["id"] in meaningful_ids
        )
        if meaningful_txns:
            overall_xirr = portfolio_xirr(meaningful_txns, tradeable_value, display_currency=display_currency)

    return {
        "total_net_worth": round(total_net_worth, 2),
        "total_assets": round(total_assets, 2),
        "total_liabilities": round(total_liabilities, 2),
        "currency": display_currency,
        "portfolio_xirr": overall_xirr,
        "allocation_by_type": [{"label": k, "value": round(v, 2)} for k, v in allocation_by_type.items()],
        "allocation_by_country": [{"label": k, "value": round(v, 2)} for k, v in allocation_by_country.items()],
        "allocation_by_currency": [{"label": k, "value": round(v, 2)} for k, v in allocation_by_currency.items()],
        "top_gainers": gainers[:5],
        "top_losers": list(reversed(losers[-5:])),
        "realized_gain": round(total_realized, 2),
        "unrealized_gain": round(total_unrealized, 2),
        "income_received": round(total_income_received, 2),
    }


def get_monthly_net_flow(
    holdings: List[Holding],
    transactions: List[HoldingTransaction],
    valuations: List[HoldingValuation],
    display_currency: str = "USD",
    months: int = 12,
) -> List[Dict]:
    """Net cash flow per month per asset type — how much money moved into
    or out of each type that month, as distinct from the type's total
    value (see build_dashboard's allocation_by_type for that).

    For quantity-based holdings (stock/mutual_fund/crypto/commodity) this
    is real activity from the transaction ledger: a buy is a positive
    contribution, a sell a negative withdrawal.

    Valuation-based holdings have no separate ledger, so the change
    between consecutive valuation entries is used as the best available
    proxy — this necessarily blends real contributions with market
    movement (e.g., real estate appreciation looks identical to money
    actually put in), unlike the transaction-ledger types where the
    number is exact. Loans use the same sign flip as everywhere else in
    this module (paying a loan down is a positive flow; borrowing more
    is negative) so a positive number always means "net worth improved
    because of this" regardless of asset type.
    """
    holdings_by_id = {h.id: h for h in holdings}
    by_month_type: Dict[str, Dict[str, float]] = {}

    def add(month_key: str, asset_type: str, amount: float):
        bucket = by_month_type.setdefault(month_key, {})
        bucket[asset_type] = bucket.get(asset_type, 0.0) + amount

    for tx in transactions:
        holding = holdings_by_id.get(tx.holding_id)
        if not holding:
            continue
        if tx.transaction_type in SHARE_CHANGE_TYPES:
            continue  # no money moves on a split or bonus
        base = tx.quantity * tx.price_per_unit
        fees = tx.fees or 0.0
        # Same fee handling as _transaction_cash_flows/compute_position: a
        # fee makes a buy cost more (contribution = base + fees) and makes a
        # sell/dividend/interest net out to less (proceeds/income = base -
        # fees) -- previously fees were always added regardless of
        # direction, so a sell or dividend with a fee understated the
        # withdrawal/overstated the income by 2x the fee.
        if tx.transaction_type == "buy":
            native_signed = base + fees
        elif tx.transaction_type == "sell":
            native_signed = -(base - fees)
        else:  # dividend/interest -- money landing in this asset type, not leaving it
            native_signed = base - fees
        amount = price_service.convert(native_signed, tx.currency, display_currency)
        add(tx.transaction_date.strftime("%Y-%m"), holding.asset_type, amount)

    valuations_by_holding: Dict[int, List[HoldingValuation]] = {}
    for v in valuations:
        valuations_by_holding.setdefault(v.holding_id, []).append(v)

    for holding_id, vals in valuations_by_holding.items():
        holding = holdings_by_id.get(holding_id)
        if not holding:
            continue
        ordered = sorted(vals, key=valuation_order)
        sign = -1 if holding.asset_type == "loan" else 1
        for prev, curr in zip(ordered, ordered[1:]):
            delta = price_service.convert(curr.value - prev.value, curr.currency, display_currency)
            add(curr.valuation_date.strftime("%Y-%m"), holding.asset_type, sign * delta)

    ordered_months = sorted(by_month_type.keys())[-months:]
    result = []
    for month in ordered_months:
        by_type = {k: round(v, 2) for k, v in by_month_type[month].items()}
        result.append({
            "month": month,
            "total_flow": round(sum(by_type.values()), 2),
            "by_asset_type": by_type,
        })
    return result


def repair_balance_history(valuations: List[HoldingValuation], events: List[tuple]) -> List[dict]:
    """Put an account's older balance lines on the date of what they record, and redo every
    balance after them. Lines saved before backdated entries were supported sit on the day they
    were typed in, with balances worked out in typing order. Each line's change (its balance minus
    the one before it) is matched to an expense, income, transfer, buy or card payment of the same
    amount (events are (date, signed amount)); the lines are then laid out by real date and the
    balances rebuilt from the first balance. The newest balance stays exactly what it is now.
    Returns what changed, as dicts; the valuations are updated in place."""
    ordered = sorted(valuations, key=valuation_order)
    if len(ordered) < 2:
        return []
    opening = ordered[0]
    deltas = {v.id: round(v.value - ordered[i - 1].value, 2) for i, v in enumerate(ordered) if i}
    pool = list(events)
    keyed = []
    for v in ordered[1:]:
        when = v.event_date
        if when is None:
            delta = deltas[v.id]
            fits = [e for e in pool if abs(round(e[1], 2) - delta) < 0.01 and e[0] <= v.valuation_date]
            if fits:
                best = max(fits, key=lambda e: e[0])
                pool.remove(best)
                when = best[0]
        else:
            pool = [e for e in pool if not (e[0] == when and abs(round(e[1], 2) - deltas[v.id]) < 0.01)]
        day = max(when or v.valuation_date, opening.valuation_date)
        keyed.append((day, v.valuation_date, v.id or 0, v, when))
    keyed.sort(key=lambda k: (k[0], k[1], k[2]))
    running = opening.value
    changes = []
    for day, _, _, v, when in keyed:
        running = round(running + deltas[v.id], 6)
        if v.valuation_date != day or abs(v.value - running) > 0.004:
            changes.append({
                "id": v.id, "notes": v.notes, "change": deltas[v.id],
                "date_was": v.valuation_date.isoformat(), "date_now": day.isoformat(),
                "balance_was": v.value, "balance_now": running,
            })
        v.valuation_date = day
        if when:
            v.event_date = day if when < opening.valuation_date else when
        v.value = running
    return changes
