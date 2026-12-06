"""
Correctness tests for the transaction-based calc engine: average cost basis,
realized/unrealized gains, XIRR, and non-tradeable valuation metrics.
"""
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.finance import xirr
from backend.holdings_service import (
    _transaction_cash_flows,
    build_dashboard,
    build_deposit_valuation,
    build_funding_valuation,
    calculate_holding_metrics,
    calculate_valuation_metrics,
    compute_position,
    get_monthly_net_flow,
    list_holdings_with_metrics,
    sells_more_than_held,
)
from backend.models import Holding, HoldingTransaction, HoldingValuation


def _tx(transaction_type, transaction_date, quantity, price_per_unit, fees=0.0, tx_id=None):
    t = HoldingTransaction(
        holding_id=1,
        user_id="00000000-0000-0000-0000-000000000000",
        transaction_type=transaction_type,
        transaction_date=transaction_date,
        quantity=quantity,
        price_per_unit=price_per_unit,
        currency="USD",
        fees=fees,
    )
    t.id = tx_id
    return t


def _holding(asset_type="stock"):
    return Holding(
        user_id="00000000-0000-0000-0000-000000000000",
        asset_type=asset_type,
        symbol="AAPL",
        name="AAPL",
        country="United States",
        account="Test",
        currency="USD",
    )


def test_average_cost_single_buy():
    txs = [_tx("buy", date(2024, 1, 1), 10, 100.0)]
    pos = compute_position(txs)
    assert pos["quantity"] == 10
    assert pos["avg_cost"] == 100.0
    assert pos["cost_basis"] == 1000.0
    assert pos["realized_gain"] == 0.0


def test_average_cost_two_buys_averages_correctly():
    # 10 @ 100 + 10 @ 200 -> 20 units @ avg cost 150
    txs = [
        _tx("buy", date(2024, 1, 1), 10, 100.0),
        _tx("buy", date(2024, 6, 1), 10, 200.0),
    ]
    pos = compute_position(txs)
    assert pos["quantity"] == 20
    assert abs(pos["avg_cost"] - 150.0) < 1e-9
    assert pos["cost_basis"] == 3000.0


def test_sell_books_realized_gain_at_avg_cost():
    # Buy 10 @ 100 (cost basis 1000, avg cost 100), sell 5 @ 150
    # Realized gain = (150 - 100) * 5 = 250; remaining 5 units still @ avg cost 100
    txs = [
        _tx("buy", date(2024, 1, 1), 10, 100.0),
        _tx("sell", date(2024, 6, 1), 5, 150.0),
    ]
    pos = compute_position(txs)
    assert pos["quantity"] == 5
    assert abs(pos["avg_cost"] - 100.0) < 1e-9
    assert abs(pos["realized_gain"] - 250.0) < 1e-9
    assert abs(pos["cost_basis"] - 500.0) < 1e-9


def test_sell_deducts_fees_from_realized_gain():
    txs = [
        _tx("buy", date(2024, 1, 1), 10, 100.0),
        _tx("sell", date(2024, 6, 1), 10, 150.0, fees=20.0),
    ]
    pos = compute_position(txs)
    # (150-100)*10 - 20 fee = 480
    assert abs(pos["realized_gain"] - 480.0) < 1e-9


def test_dividend_does_not_change_quantity_or_cost_basis():
    txs = [
        _tx("buy", date(2024, 1, 1), 10, 100.0),
        _tx("dividend", date(2024, 6, 1), 1, 25.0),
    ]
    pos = compute_position(txs)
    assert pos["quantity"] == 10
    assert pos["cost_basis"] == 1000.0
    assert pos["avg_cost"] == 100.0
    assert pos["income_received"] == 25.0


def test_interest_accumulates_alongside_dividends():
    txs = [
        _tx("buy", date(2024, 1, 1), 10, 100.0),
        _tx("dividend", date(2024, 3, 1), 1, 10.0),
        _tx("interest", date(2024, 9, 1), 1, 5.0),
    ]
    pos = compute_position(txs)
    assert pos["income_received"] == 15.0


def test_dividend_fees_reduce_income_received():
    txs = [_tx("dividend", date(2024, 3, 1), 1, 25.0, fees=2.0)]
    pos = compute_position(txs)
    assert pos["income_received"] == 23.0


def test_holding_metrics_exposes_income_received():
    holding = _holding()
    txs = [
        _tx("buy", date.today() - timedelta(days=200), 10, 100.0),
        _tx("dividend", date.today() - timedelta(days=100), 1, 15.0),
    ]
    metrics = calculate_holding_metrics(holding, txs, current_price=110.0)
    assert metrics["income_received"] == 15.0
    # Dividend income counts as a real XIRR inflow, same direction as a sell.
    assert metrics["xirr"] is not None


def test_holding_metrics_unrealized_gain_with_live_price():
    holding = _holding()
    txs = [_tx("buy", date.today() - timedelta(days=365), 10, 100.0)]
    metrics = calculate_holding_metrics(holding, txs, current_price=120.0)
    assert metrics["quantity"] == 10
    assert abs(metrics["unrealized_gain"] - 200.0) < 1e-9
    assert abs(metrics["current_value"] - 1200.0) < 1e-9
    # ~20% return over ~1 year -> xirr should be close to 0.20
    assert metrics["xirr"] is not None
    assert abs(metrics["xirr"] - 0.20) < 0.02


def test_holding_metrics_falls_back_to_avg_cost_without_live_price():
    holding = _holding()
    txs = [_tx("buy", date.today() - timedelta(days=100), 10, 100.0)]
    metrics = calculate_holding_metrics(holding, txs, current_price=None)
    assert metrics["current_value"] == 1000.0
    assert metrics["unrealized_gain"] == 0.0


def test_xirr_doubling_in_one_year_is_about_100_percent():
    flows = [
        (date(2023, 1, 1), -1000.0),
        (date(2024, 1, 1), 2000.0),
    ]
    rate = xirr(flows)
    assert rate is not None
    assert abs(rate - 1.0) < 0.02


def test_xirr_requires_both_inflow_and_outflow():
    assert xirr([(date(2023, 1, 1), -1000.0), (date(2024, 1, 1), -500.0)]) is None
    assert xirr([(date(2023, 1, 1), 1000.0)]) is None


def test_valuation_metrics_real_estate_gain():
    holding = _holding(asset_type="real_estate")
    valuations = [
        HoldingValuation(holding_id=1, user_id=holding.user_id, valuation_date=date(2023, 1, 1), value=200000.0, currency="USD"),
        HoldingValuation(holding_id=1, user_id=holding.user_id, valuation_date=date(2024, 1, 1), value=220000.0, currency="USD"),
    ]
    metrics = calculate_valuation_metrics(holding, valuations)
    assert metrics["current_value"] == 220000.0
    assert metrics["gain"] == 20000.0


def test_valuation_metrics_loan_is_negative():
    holding = _holding(asset_type="loan")
    valuations = [
        HoldingValuation(holding_id=1, user_id=holding.user_id, valuation_date=date(2024, 1, 1), value=5000.0, currency="USD"),
    ]
    metrics = calculate_valuation_metrics(holding, valuations)
    assert metrics["current_value"] == -5000.0


def test_valuation_metrics_empty_history():
    holding = _holding(asset_type="cash")
    metrics = calculate_valuation_metrics(holding, [])
    assert metrics["current_value"] == 0.0
    assert metrics["history"] == []


def test_monthly_net_flow_buy_is_positive_sell_is_negative():
    holding = _holding(asset_type="stock")
    holding.id = 1
    transactions = [
        _tx("buy", date(2026, 3, 5), 10, 100.0),   # +1000
        _tx("sell", date(2026, 3, 20), 4, 120.0),  # -480
    ]
    result = get_monthly_net_flow([holding], transactions, [])
    assert result == [{"month": "2026-03", "total_flow": 520.0, "by_asset_type": {"stock": 520.0}}]


def test_monthly_net_flow_dividend_is_positive_not_a_withdrawal():
    holding = _holding(asset_type="stock")
    holding.id = 1
    transactions = [
        _tx("buy", date(2026, 3, 5), 10, 100.0),      # +1000
        _tx("dividend", date(2026, 3, 20), 1, 25.0),  # +25, not -25
    ]
    result = get_monthly_net_flow([holding], transactions, [])
    assert result == [{"month": "2026-03", "total_flow": 1025.0, "by_asset_type": {"stock": 1025.0}}]


def test_monthly_net_flow_includes_fees_in_buy_amount():
    holding = _holding(asset_type="stock")
    holding.id = 1
    transactions = [_tx("buy", date(2026, 3, 5), 10, 100.0, fees=5.0)]
    result = get_monthly_net_flow([holding], transactions, [])
    assert result[0]["total_flow"] == 1005.0


def test_monthly_net_flow_subtracts_fees_from_sell_amount():
    # Regression: fees were previously always *added* regardless of
    # direction, so a sell with a fee understated the withdrawal (should
    # net out to less money leaving the position, i.e. a smaller-magnitude
    # negative flow) instead of overstating it.
    holding = _holding(asset_type="stock")
    holding.id = 1
    transactions = [_tx("sell", date(2026, 3, 5), 4, 120.0, fees=10.0)]
    result = get_monthly_net_flow([holding], transactions, [])
    assert result[0]["total_flow"] == -470.0  # -(4*120 - 10), not -(4*120 + 10)


def test_monthly_net_flow_subtracts_fees_from_dividend_amount():
    holding = _holding(asset_type="stock")
    holding.id = 1
    transactions = [_tx("dividend", date(2026, 3, 5), 1, 25.0, fees=2.0)]
    result = get_monthly_net_flow([holding], transactions, [])
    assert result[0]["total_flow"] == 23.0  # 25 - 2, not 25 + 2


def test_monthly_net_flow_valuation_delta_for_real_estate():
    holding = _holding(asset_type="real_estate")
    holding.id = 2
    valuations = [
        HoldingValuation(holding_id=2, user_id=holding.user_id, valuation_date=date(2026, 2, 1), value=400000.0, currency="USD"),
        HoldingValuation(holding_id=2, user_id=holding.user_id, valuation_date=date(2026, 3, 1), value=410000.0, currency="USD"),
    ]
    result = get_monthly_net_flow([holding], [], valuations)
    # Only the delta (Feb -> Mar) counts; the first valuation has no prior point to diff against.
    assert result == [{"month": "2026-03", "total_flow": 10000.0, "by_asset_type": {"real_estate": 10000.0}}]


def test_monthly_net_flow_loan_paydown_is_positive():
    holding = _holding(asset_type="loan")
    holding.id = 3
    valuations = [
        HoldingValuation(holding_id=3, user_id=holding.user_id, valuation_date=date(2026, 2, 1), value=5000.0, currency="USD"),
        HoldingValuation(holding_id=3, user_id=holding.user_id, valuation_date=date(2026, 3, 1), value=4000.0, currency="USD"),
    ]
    result = get_monthly_net_flow([holding], [], valuations)
    # Balance dropped by 1000 -> net worth improved by 1000 -> positive flow.
    assert result[0]["by_asset_type"]["loan"] == 1000.0


def test_monthly_net_flow_loan_increase_is_negative():
    holding = _holding(asset_type="loan")
    holding.id = 4
    valuations = [
        HoldingValuation(holding_id=4, user_id=holding.user_id, valuation_date=date(2026, 2, 1), value=5000.0, currency="USD"),
        HoldingValuation(holding_id=4, user_id=holding.user_id, valuation_date=date(2026, 3, 1), value=6000.0, currency="USD"),
    ]
    result = get_monthly_net_flow([holding], [], valuations)
    assert result[0]["by_asset_type"]["loan"] == -1000.0


def test_monthly_net_flow_groups_multiple_types_in_same_month():
    stock = _holding(asset_type="stock")
    stock.id = 1
    cash = _holding(asset_type="cash")
    cash.id = 5
    transactions = [_tx("buy", date(2026, 3, 5), 10, 100.0)]  # +1000 stock
    valuations = [
        HoldingValuation(holding_id=5, user_id=cash.user_id, valuation_date=date(2026, 2, 1), value=2000.0, currency="USD"),
        HoldingValuation(holding_id=5, user_id=cash.user_id, valuation_date=date(2026, 3, 1), value=2500.0, currency="USD"),  # +500 cash
    ]
    result = get_monthly_net_flow([stock, cash], transactions, valuations)
    assert result[0]["total_flow"] == 1500.0
    assert result[0]["by_asset_type"] == {"stock": 1000.0, "cash": 500.0}


def test_monthly_net_flow_limits_to_trailing_n_months():
    holding = _holding(asset_type="stock")
    holding.id = 1
    transactions = [_tx("buy", date(2026, m, 1), 1, 100.0) for m in range(1, 7)]
    result = get_monthly_net_flow([holding], transactions, [], months=3)
    assert [r["month"] for r in result] == ["2026-04", "2026-05", "2026-06"]


def test_monthly_net_flow_empty_without_activity():
    assert get_monthly_net_flow([], [], []) == []


def test_build_dashboard_omits_portfolio_xirr_without_transactions():
    holding = _holding(asset_type="stock")
    holding.id = 1
    metrics = [{"id": 1, "asset_type": "stock", "country": "United States", "currency": "USD", "display_value": 1000.0, "quantity": 0}]
    result = build_dashboard(metrics, {1: holding})
    assert result["portfolio_xirr"] is None


def test_build_dashboard_computes_portfolio_xirr_from_transactions():
    holding = _holding(asset_type="stock")
    holding.id = 1
    # quantity omitted (defaults to 0 via .get in build_dashboard) so the "this month mover"
    # lookup — which needs a live historical-price call — is skipped; irrelevant to this test.
    metrics = [{"id": 1, "asset_type": "stock", "country": "United States", "currency": "USD", "display_value": 2000.0, "cost_basis": 1000.0}]
    transactions = [_tx("buy", date.today() - timedelta(days=365), 10, 100.0)]  # bought for 1000, worth 2000 a year later
    result = build_dashboard(metrics, {1: holding}, all_transactions=transactions)
    assert result["portfolio_xirr"] is not None
    assert result["portfolio_xirr"] > 0.9  # doubled in ~1 year -> XIRR near 100%


def test_portfolio_xirr_converts_each_transactions_own_currency():
    """Regression: portfolio_xirr previously combined raw native-currency
    transaction amounts with a total_current_value that's already in
    display_currency -- fine for an all-USD portfolio, meaningless once a
    non-USD holding is involved. Each transaction must be converted using
    its *own* currency before being combined with the others."""
    from unittest.mock import patch

    from backend.holdings_service import portfolio_xirr

    usd_tx = _tx("buy", date(2026, 1, 1), 10, 100.0)  # native -1000 USD
    inr_tx = _tx("buy", date(2026, 1, 1), 100, 8300.0)  # native -830000 INR
    inr_tx.currency = "INR"

    captured = {}

    def fake_xirr(cash_flows):
        captured["flows"] = list(cash_flows)
        return 0.42

    def fake_convert(amount, from_ccy, to_ccy):
        return amount / 83.0 if from_ccy == "INR" else amount

    with patch("backend.holdings_service.xirr", side_effect=fake_xirr), \
         patch("backend.holdings_service.price_service.convert", side_effect=fake_convert):
        result = portfolio_xirr([usd_tx, inr_tx], total_current_value=11000.0, display_currency="USD")

    assert result == 0.42
    amounts = sorted(amount for (_d, amount) in captured["flows"])
    # -830000 INR / 83 = -10000 USD (converted), -1000 USD (unconverted, same currency), +11000 ending value.
    assert amounts == [-10000.0, -1000.0, 11000.0]


def test_build_dashboard_ignores_valuation_based_holdings_for_portfolio_xirr():
    holding = _holding(asset_type="real_estate")
    holding.id = 1
    metrics = [{"id": 1, "asset_type": "real_estate", "country": "United States", "currency": "USD", "display_value": 500000.0}]
    # No transactions at all for a valuation-based holding (it wouldn't have any) -> no XIRR to compute.
    result = build_dashboard(metrics, {1: holding}, all_transactions=[])
    assert result["portfolio_xirr"] is None


def test_build_dashboard_all_negative_movers_land_in_losers_not_gainers():
    """Regression: top_gainers was previously just movers[:5] regardless of
    sign, so a portfolio with 5 or fewer movers that were all down still
    showed them all under "Top Gainers" with "Top Losers" left empty."""
    from unittest.mock import patch

    holdings_by_id = {}
    metrics = []
    for i, (name, current) in enumerate([("A", 90.0), ("B", 80.0), ("C", 70.0)], start=1):
        h = _holding(asset_type="stock")
        h.id = i
        h.symbol = name
        holdings_by_id[i] = h
        metrics.append({
            "id": i, "asset_type": "stock", "country": "United States", "currency": "USD",
            "display_value": 1000.0, "quantity": 10, "symbol": name, "name": name, "current_price": current,
        })

    with patch("backend.holdings_service._past_prices", side_effect=lambda cands, cutoff: {(c["asset_type"], c["symbol"], c["currency"]): 100.0 for c in cands}):
        result = build_dashboard(metrics, holdings_by_id)

    assert result["top_gainers"] == []
    assert {m["symbol"] for m in result["top_losers"]} == {"A", "B", "C"}


def test_build_dashboard_gainers_and_losers_never_overlap():
    """Regression: with 6-9 movers, movers[-5:] (the old top_losers slice)
    could include indices already covered by movers[:5] (top_gainers)."""
    from unittest.mock import patch

    holdings_by_id = {}
    metrics = []
    changes = [("A", 150.0), ("B", 140.0), ("C", 130.0), ("D", 120.0), ("E", 90.0), ("F", 80.0), ("G", 70.0), ("H", 60.0)]
    for i, (name, current) in enumerate(changes, start=1):
        h = _holding(asset_type="stock")
        h.id = i
        h.symbol = name
        holdings_by_id[i] = h
        metrics.append({
            "id": i, "asset_type": "stock", "country": "United States", "currency": "USD",
            "display_value": 1000.0, "quantity": 10, "symbol": name, "name": name, "current_price": current,
        })

    with patch("backend.holdings_service._past_prices", side_effect=lambda cands, cutoff: {(c["asset_type"], c["symbol"], c["currency"]): 100.0 for c in cands}):
        result = build_dashboard(metrics, holdings_by_id)

    gainer_symbols = {m["symbol"] for m in result["top_gainers"]}
    loser_symbols = {m["symbol"] for m in result["top_losers"]}
    assert gainer_symbols == {"A", "B", "C", "D"}
    assert loser_symbols == {"E", "F", "G", "H"}
    assert gainer_symbols.isdisjoint(loser_symbols)


def test_build_funding_valuation_deducts_cost_from_latest_cash_balance():
    cash = _holding(asset_type="cash")
    cash.id = 9
    valuations = [HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2026, 1, 1), value=5000.0, currency="USD")]
    val = build_funding_valuation(cash, valuations, amount=1200.0, amount_currency="USD", on_date=date(2026, 2, 1), acting_user_id=cash.user_id)
    assert val.value == 3800.0
    assert val.currency == "USD"
    assert val.holding_id == 9


def test_build_funding_valuation_converts_currency():
    from unittest.mock import patch

    cash = _holding(asset_type="cash")
    cash.id = 9
    cash.currency = "USD"
    valuations = [HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2026, 1, 1), value=1000.0, currency="USD")]
    # Spending an INR amount out of a USD cash balance should convert first, not subtract raw INR from raw USD.
    with patch("backend.holdings_service.price_service.convert", return_value=10.0) as mock_convert:
        val = build_funding_valuation(cash, valuations, amount=830.0, amount_currency="INR", on_date=date(2026, 2, 1), acting_user_id=cash.user_id)
    mock_convert.assert_called_once_with(830.0, "INR", "USD")
    assert val.value == 990.0


def test_build_funding_valuation_rejects_non_cash_source():
    stock = _holding(asset_type="stock")
    stock.id = 1
    import pytest
    with pytest.raises(ValueError):
        build_funding_valuation(stock, [], amount=100.0, amount_currency="USD", on_date=date(2026, 2, 1), acting_user_id=stock.user_id)


def test_build_funding_valuation_rejects_cash_with_no_history():
    cash = _holding(asset_type="cash")
    cash.id = 9
    import pytest
    with pytest.raises(ValueError):
        build_funding_valuation(cash, [], amount=100.0, amount_currency="USD", on_date=date(2026, 2, 1), acting_user_id=cash.user_id)


def test_build_funding_valuation_uses_balance_as_of_date_not_latest_overall():
    """Regression: a backdated transaction (e.g. a CSV import row processed
    out of chronological order, or an older transaction added after newer
    data already exists) used to deduct from the globally-latest balance
    regardless of on_date -- so a 2020 transaction could be computed
    against a 2026 balance that, chronologically, didn't exist yet at the
    time. Must use the balance as of just before on_date instead."""
    cash = _holding(asset_type="cash")
    cash.id = 9
    valuations = [
        HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2020, 1, 1), value=1000.0, currency="USD"),
        HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2026, 1, 1), value=5000.0, currency="USD"),
    ]
    # A backdated 2021 transaction should deduct from the 2020 balance
    # (1000), not the later 2026 one (5000).
    val = build_funding_valuation(cash, valuations, amount=200.0, amount_currency="USD", on_date=date(2021, 6, 1), acting_user_id=cash.user_id)
    assert val.value == 800.0


def test_build_funding_valuation_falls_back_to_zero_when_nothing_recorded_before_the_date():
    cash = _holding(asset_type="cash")
    cash.id = 9
    valuations = [HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2026, 1, 1), value=5000.0, currency="USD")]
    # on_date is earlier than every recorded valuation -- nothing known yet at that point, so the baseline is 0.
    val = build_funding_valuation(cash, valuations, amount=200.0, amount_currency="USD", on_date=date(2020, 1, 1), acting_user_id=cash.user_id)
    assert val.value == -200.0


def test_build_deposit_valuation_adds_income_to_latest_cash_balance():
    cash = _holding(asset_type="cash")
    cash.id = 9
    valuations = [HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2026, 1, 1), value=5000.0, currency="USD")]
    val = build_deposit_valuation(cash, valuations, amount=3000.0, amount_currency="USD", on_date=date(2026, 2, 1), acting_user_id=cash.user_id)
    assert val.value == 8000.0
    assert val.currency == "USD"
    assert val.holding_id == 9


def test_build_deposit_valuation_uses_balance_as_of_date_not_latest_overall():
    # Same regression as build_funding_valuation: a backdated deposit
    # (e.g. sell proceeds from an out-of-order CSV import row) must add
    # onto the balance as of that date, not a later one.
    cash = _holding(asset_type="cash")
    cash.id = 9
    valuations = [
        HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2020, 1, 1), value=1000.0, currency="USD"),
        HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2026, 1, 1), value=5000.0, currency="USD"),
    ]
    val = build_deposit_valuation(cash, valuations, amount=200.0, amount_currency="USD", on_date=date(2021, 6, 1), acting_user_id=cash.user_id)
    assert val.value == 1200.0


def test_build_deposit_valuation_converts_currency():
    from unittest.mock import patch

    cash = _holding(asset_type="cash")
    cash.id = 9
    cash.currency = "USD"
    valuations = [HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2026, 1, 1), value=1000.0, currency="USD")]
    # Depositing an INR salary into a USD cash balance should convert first, not add raw INR to raw USD.
    with patch("backend.holdings_service.price_service.convert", return_value=50.0) as mock_convert:
        val = build_deposit_valuation(cash, valuations, amount=4150.0, amount_currency="INR", on_date=date(2026, 2, 1), acting_user_id=cash.user_id)
    mock_convert.assert_called_once_with(4150.0, "INR", "USD")
    assert val.value == 1050.0


def test_build_deposit_valuation_rejects_non_cash_target():
    stock = _holding(asset_type="stock")
    stock.id = 1
    import pytest
    with pytest.raises(ValueError):
        build_deposit_valuation(stock, [], amount=100.0, amount_currency="USD", on_date=date(2026, 2, 1), acting_user_id=stock.user_id)


def test_build_deposit_valuation_starts_from_zero_with_no_history():
    # Unlike funding (can't spend from nothing), depositing into a cash
    # holding with no recorded balance yet is fine -- it just starts at 0.
    cash = _holding(asset_type="cash")
    cash.id = 9
    val = build_deposit_valuation(cash, [], amount=500.0, amount_currency="USD", on_date=date(2026, 2, 1), acting_user_id=cash.user_id)
    assert val.value == 500.0


def test_build_deposit_valuation_defaults_to_income_note():
    cash = _holding(asset_type="cash")
    cash.id = 9
    val = build_deposit_valuation(cash, [], amount=500.0, amount_currency="USD", on_date=date(2026, 2, 1), acting_user_id=cash.user_id)
    assert val.notes == "Deposited from income"


def test_build_deposit_valuation_accepts_a_custom_note():
    # smart_import_service uses this for a sell's proceeds landing back in
    # the funding account -- "Deposited from income" would be a wrong
    # description for that case.
    cash = _holding(asset_type="cash")
    cash.id = 9
    val = build_deposit_valuation(
        cash, [], amount=500.0, amount_currency="USD", on_date=date(2026, 2, 1), acting_user_id=cash.user_id,
        notes="Proceeds from selling AAPL",
    )
    assert val.notes == "Proceeds from selling AAPL"


def test_build_dashboard_sums_display_currency_gains_not_native_currency():
    """A USD holding and an INR holding must have their gains converted to
    the same display currency before being added together — summing the
    raw native-currency figures would silently add mismatched currencies."""
    usd_holding = _holding(asset_type="stock")
    usd_holding.id = 1
    inr_holding = _holding(asset_type="stock")
    inr_holding.id = 2
    inr_holding.currency = "INR"

    metrics = [
        {
            "id": 1, "asset_type": "stock", "country": "United States", "currency": "USD", "display_value": 1000.0,
            "realized_gain": 100.0, "display_realized_gain": 100.0,  # USD -> USD, no conversion
            "unrealized_gain": 50.0, "display_unrealized_gain": 50.0,
        },
        {
            "id": 2, "asset_type": "stock", "country": "India", "currency": "INR", "display_value": 500.0,
            # 8300 INR realized gain converts to 100 USD at an ~83 rate — if
            # the aggregation used the raw "realized_gain" (8300) instead of
            # "display_realized_gain" (100), the total would be wildly off.
            "realized_gain": 8300.0, "display_realized_gain": 100.0,
            "unrealized_gain": 4150.0, "display_unrealized_gain": 50.0,
        },
    ]
    result = build_dashboard(metrics, {1: usd_holding, 2: inr_holding})
    assert result["realized_gain"] == 200.0
    assert result["unrealized_gain"] == 100.0


def test_build_dashboard_subtracts_liabilities_from_net_worth_but_not_assets():
    """total_net_worth must be assets minus liabilities, but allocation_by_*
    (used as a rebalance-percentage denominator via total_assets) stays
    asset-only — debt isn't part of "how your assets are allocated"."""
    holding = _holding(asset_type="stock")
    holding.id = 1
    metrics = [{"id": 1, "asset_type": "stock", "country": "United States", "currency": "USD", "display_value": 1000.0}]
    result = build_dashboard(metrics, {1: holding}, total_liabilities=300.0)
    assert result["total_assets"] == 1000.0
    assert result["total_liabilities"] == 300.0
    assert result["total_net_worth"] == 700.0
    assert sum(a["value"] for a in result["allocation_by_type"]) == 1000.0


def test_build_dashboard_groups_allocation_by_currency():
    usd_holding = _holding(asset_type="stock")
    usd_holding.id = 1
    inr_holding = _holding(asset_type="stock")
    inr_holding.id = 2
    inr_holding.currency = "INR"
    metrics = [
        {"id": 1, "asset_type": "stock", "country": "United States", "currency": "USD", "display_value": 1000.0},
        {"id": 2, "asset_type": "stock", "country": "India", "currency": "INR", "display_value": 500.0},
    ]
    result = build_dashboard(metrics, {1: usd_holding, 2: inr_holding})
    by_currency = {a["label"]: a["value"] for a in result["allocation_by_currency"]}
    assert by_currency == {"USD": 1000.0, "INR": 500.0}


def test_list_holdings_with_metrics_batches_transactions_and_valuations_in_one_query_each():
    """Regression test: list_holdings_with_metrics used to issue one
    HoldingTransaction/HoldingValuation query per holding inside its loop --
    an N+1 that scaled with portfolio size for no reason, since every
    holding's full history was always going to be read regardless of how
    many other holdings existed. Fixed to two bulk `IN` queries total.
    Verified live against the real DB too: 5 holdings (3 stock + 2 cash)
    -> exactly 2 queries against those tables, not 5."""
    from unittest.mock import MagicMock, patch

    stocks = []
    for i in range(3):
        h = _holding(asset_type="stock")
        h.id = i + 1
        h.symbol = f"TEST{i}"
        stocks.append(h)
    cashes = []
    for i in range(2):
        h = _holding(asset_type="cash")
        h.id = i + 10
        cashes.append(h)
    holdings = stocks + cashes

    # Both .filter() (the bulk-IN fix) and .filter_by() (the old per-holding
    # call) resolve to an empty list -- the regression check below is the
    # call_count assertions, not an incidental crash from an unconfigured
    # mock path if someone reverts to the per-holding query style.
    mock_tx_query = MagicMock()
    mock_tx_query.filter.return_value.all.return_value = []
    mock_tx_query.filter_by.return_value.all.return_value = []
    mock_val_query = MagicMock()
    mock_val_query.filter.return_value.all.return_value = []
    mock_val_query.filter_by.return_value.all.return_value = []

    with patch("backend.holdings_service.HoldingTransaction") as mock_tx_model, \
         patch("backend.holdings_service.HoldingValuation") as mock_val_model, \
         patch("backend.holdings_service.price_service") as mock_price_service:
        mock_tx_model.query = mock_tx_query
        mock_tx_model.holding_id.in_ = lambda ids: ids  # pass-through, just needs to be callable
        mock_val_model.query = mock_val_query
        mock_val_model.holding_id.in_ = lambda ids: ids
        mock_price_service.get_current_price.return_value = 100.0
        mock_price_service.convert.side_effect = lambda amount, *_: amount

        list_holdings_with_metrics(holdings, display_currency="USD")

    assert mock_tx_query.filter.call_count == 1
    assert mock_val_query.filter.call_count == 1


def test_list_holdings_with_metrics_keeps_prices_separate_by_currency():
    """Regression: the live-price cache was keyed on (asset_type, symbol)
    only, dropping currency -- two holdings of the same symbol priced in
    different currencies (e.g. one BTC holding in USD, one in INR)
    collapsed onto whichever currency's fetch landed last in the cache
    dict, silently pricing one of them off by the exchange rate."""
    from unittest.mock import patch

    btc_usd = _holding(asset_type="crypto")
    btc_usd.id = 1
    btc_usd.symbol = "bitcoin"
    btc_usd.currency = "USD"

    btc_inr = _holding(asset_type="crypto")
    btc_inr.id = 2
    btc_inr.symbol = "bitcoin"
    btc_inr.currency = "INR"

    def fake_get_current_price(asset_type, symbol, currency):
        return 60000.0 if currency == "USD" else 5000000.0

    with patch("backend.holdings_service.HoldingTransaction") as mock_tx_model, \
         patch("backend.holdings_service.HoldingValuation") as mock_val_model, \
         patch("backend.holdings_service.price_service") as mock_price_service:
        mock_tx_model.query.filter.return_value.all.return_value = []
        mock_val_model.query.filter.return_value.all.return_value = []
        mock_price_service.get_current_price.side_effect = fake_get_current_price
        mock_price_service.convert.side_effect = lambda amount, *_: amount

        results = list_holdings_with_metrics([btc_usd, btc_inr], display_currency="USD")

    by_id = {r["id"]: r for r in results}
    assert by_id[1]["current_price"] == 60000.0
    assert by_id[2]["current_price"] == 5000000.0


def test_list_holdings_with_metrics_uses_a_price_saved_today_without_a_live_lookup(monkeypatch):
    """Prices refresh once a day: a stored price from today must be used and no live lookup made."""
    from unittest.mock import patch

    from backend import holdings_service

    stock = _holding(asset_type="stock")
    stock.id = 1
    stock.symbol = "AAPL"
    stock.currency = "USD"
    monkeypatch.setattr(holdings_service, "_recent_stored_prices", lambda keys: {("stock", "AAPL", "USD"): 123.0})

    with patch("backend.holdings_service.HoldingTransaction") as mock_tx_model, \
         patch("backend.holdings_service.HoldingValuation") as mock_val_model, \
         patch("backend.holdings_service.price_service") as mock_price_service:
        mock_tx_model.query.filter.return_value.all.return_value = []
        mock_val_model.query.filter.return_value.all.return_value = []
        mock_price_service.convert.side_effect = lambda amount, *_: amount

        results = list_holdings_with_metrics([stock], display_currency="USD")

    assert results[0]["current_price"] == 123.0
    mock_price_service.get_current_price.assert_not_called()


def test_list_holdings_with_metrics_computes_display_x_fields_via_real_conversion():
    """A holding in a non-display currency must have its display_value
    (and display_cost_basis/display_realized_gain/display_unrealized_gain)
    actually converted, not just copied from the native-currency figure --
    summing native-currency values across holdings in different
    currencies is the exact bug class this app specifically guards
    against (see README's multi-currency-aggregation highlight)."""
    from unittest.mock import MagicMock, patch

    inr_cash = _holding(asset_type="cash")
    inr_cash.id = 1
    inr_cash.currency = "INR"

    valuation = MagicMock(holding_id=1, value=83000.0, valuation_date=date(2026, 1, 1))

    mock_val_query = MagicMock()
    mock_val_query.filter.return_value.all.return_value = [valuation]

    with patch("backend.holdings_service.HoldingTransaction") as mock_tx_model, \
         patch("backend.holdings_service.HoldingValuation") as mock_val_model, \
         patch("backend.holdings_service.price_service") as mock_price_service:
        mock_tx_model.query.filter.return_value.all.return_value = []
        mock_val_model.query = mock_val_query
        mock_val_model.holding_id.in_ = lambda ids: ids
        # 83000 INR -> $1000 USD, i.e. divide by 83 -- a real conversion,
        # not the pass-through used by the N+1 regression test above.
        mock_price_service.convert.side_effect = lambda amount, from_ccy, to_ccy: amount / 83.0 if from_ccy == "INR" else amount

        results = list_holdings_with_metrics([inr_cash], display_currency="USD")

    assert len(results) == 1
    result = results[0]
    assert result["current_value"] == 83000.0  # native currency untouched
    assert result["display_value"] == 1000.0  # converted to display currency


def test_list_holdings_with_metrics_exposes_display_total_gain_for_quantity_based():
    """Regression: total_gain/gain were the only gain figures ever exposed
    for sorting/display, and both stay in the holding's own currency --
    Portfolio's Gain column and sort previously used these directly,
    showing/ranking an INR holding's raw rupee gain next to a USD
    holding's dollar gain as if they were the same unit. display_value
    proves this same class of bug was already guarded against for the
    headline figure; total_gain/gain never got the same treatment."""
    from unittest.mock import patch

    inr_stock = _holding(asset_type="stock")
    inr_stock.id = 1
    inr_stock.currency = "INR"
    txs = [_tx("buy", date.today() - timedelta(days=365), 10, 8300.0)]
    for t in txs:
        t.currency = "INR"

    with patch("backend.holdings_service.HoldingTransaction") as mock_tx_model, \
         patch("backend.holdings_service.HoldingValuation") as mock_val_model, \
         patch("backend.holdings_service.price_service") as mock_price_service:
        mock_tx_model.query.filter.return_value.all.return_value = txs
        mock_val_model.query.filter.return_value.all.return_value = []
        mock_price_service.get_current_price.return_value = 9130.0  # +10% in INR
        mock_price_service.convert.side_effect = lambda amount, from_ccy, to_ccy: amount / 83.0 if from_ccy == "INR" else amount

        results = list_holdings_with_metrics([inr_stock], display_currency="USD")

    result = results[0]
    assert result["total_gain"] == 8300.0  # native INR: (9130-8300)*10
    assert abs(result["display_total_gain"] - 8300.0 / 83.0) < 1e-9  # converted to USD


def test_list_holdings_with_metrics_exposes_display_gain_for_valuation_based():
    from unittest.mock import patch

    inr_real_estate = _holding(asset_type="real_estate")
    inr_real_estate.id = 1
    inr_real_estate.currency = "INR"
    valuations = [
        HoldingValuation(holding_id=1, user_id=inr_real_estate.user_id, valuation_date=date(2024, 1, 1), value=8300000.0, currency="INR"),
        HoldingValuation(holding_id=1, user_id=inr_real_estate.user_id, valuation_date=date(2026, 1, 1), value=9130000.0, currency="INR"),
    ]

    with patch("backend.holdings_service.HoldingTransaction") as mock_tx_model, \
         patch("backend.holdings_service.HoldingValuation") as mock_val_model, \
         patch("backend.holdings_service.price_service") as mock_price_service:
        mock_tx_model.query.filter.return_value.all.return_value = []
        mock_val_model.query.filter.return_value.all.return_value = valuations
        mock_price_service.convert.side_effect = lambda amount, from_ccy, to_ccy: amount / 83.0 if from_ccy == "INR" else amount

        results = list_holdings_with_metrics([inr_real_estate], display_currency="USD")

    result = results[0]
    assert result["gain"] == 830000.0  # native INR
    assert abs(result["display_gain"] - 830000.0 / 83.0) < 1e-9  # converted to USD


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])


def test_sells_more_than_held_flags_only_real_oversells():
    buy = _tx("buy", date(2025, 1, 1), 10, 100, tx_id=1)
    ok_sell = _tx("sell", date(2025, 2, 1), 10, 120, tx_id=2)
    too_big = _tx("sell", date(2025, 2, 1), 11, 120, tx_id=3)
    early_sell = _tx("sell", date(2024, 12, 1), 1, 120, tx_id=4)
    assert sells_more_than_held([buy, ok_sell]) is False
    assert sells_more_than_held([buy, too_big]) is True
    # Selling before the buy happened means nothing was held yet.
    assert sells_more_than_held([buy, early_sell]) is True


def test_split_multiplies_shares_and_keeps_total_cost():
    pos = compute_position([
        _tx("buy", date(2024, 1, 1), 10, 100, tx_id=1),
        _tx("split", date(2024, 6, 1), 2, 0, tx_id=2),
    ])
    assert pos["quantity"] == 20
    assert pos["cost_basis"] == 1000
    assert pos["avg_cost"] == 50


def test_bonus_adds_free_shares_and_lowers_average_cost():
    pos = compute_position([
        _tx("buy", date(2024, 1, 1), 10, 100, tx_id=1),
        _tx("bonus", date(2024, 6, 1), 5, 0, tx_id=2),
    ])
    assert pos["quantity"] == 15
    assert pos["cost_basis"] == 1000
    assert round(pos["avg_cost"], 4) == round(1000 / 15, 4)


def test_split_and_bonus_have_no_cash_flow_and_sell_after_split_is_allowed():
    txs = [
        _tx("buy", date(2024, 1, 1), 10, 100, tx_id=1),
        _tx("split", date(2024, 6, 1), 2, 0, tx_id=2),
        _tx("sell", date(2024, 7, 1), 20, 60, tx_id=3),
    ]
    assert len(_transaction_cash_flows(txs)) == 2
    assert sells_more_than_held(txs) is False
    assert compute_position(txs)["realized_gain"] == 200  # (60 - 50) * 20
    assert sells_more_than_held(txs + [_tx("sell", date(2024, 8, 1), 1, 60, tx_id=4)]) is True


def test_dashboard_xirr_counts_fully_sold_holdings():
    """A stock that was bought and fully sold has 0 cost basis now, but its profit still belongs in the overall XIRR."""
    h1, h2 = _holding(asset_type="stock"), _holding(asset_type="stock")
    h1.id, h2.id = 1, 2
    metrics = [
        {"id": 1, "asset_type": "stock", "country": "United States", "currency": "USD", "display_value": 1000.0, "cost_basis": 1000.0},
        {"id": 2, "asset_type": "stock", "country": "United States", "currency": "USD", "display_value": 0.0, "cost_basis": 0.0},
    ]
    year_ago, now = date.today() - timedelta(days=365), date.today()
    flat_buy = _tx("buy", year_ago, 10, 100.0)  # holding 1: bought 1000, still worth 1000
    winner_buy = _tx("buy", year_ago, 10, 100.0)
    winner_buy.holding_id = 2
    winner_sell = _tx("sell", now, 10, 200.0)
    winner_sell.holding_id = 2
    result = build_dashboard(metrics, {1: h1, 2: h2}, all_transactions=[flat_buy, winner_buy, winner_sell])
    # 2000 in, 2000 (sale) + 1000 (still held) out a year later: about 41% a year, not 0%
    assert result["portfolio_xirr"] is not None
    assert result["portfolio_xirr"] > 0.3



def test_live_prices_are_saved_once_per_day_in_one_batch(monkeypatch):
    from backend import holdings_service, price_service

    holdings_service._saved_live_prices.clear()
    batches = []
    monkeypatch.setattr(price_service, "cache_prices_bulk", lambda rows: batches.append(list(rows)))
    holdings_service._remember_live_prices({
        ("stock", "SAVEME", "USD"): 55.5, ("stock", "AND-ONE", "USD"): 7.0,
        ("stock", "NOPRICE", "USD"): None, ("commodity", "GOLD", "USD"): 9.0,
    })
    holdings_service._remember_live_prices({("stock", "SAVEME", "USD"): 56.0})  # same day: not written again
    assert len(batches) == 1
    assert sorted((r[0], r[1], r[3], r[4], r[5]) for r in batches[0]) == [
        ("stock", "AND-ONE", 7.0, "USD", "live"),
        ("stock", "SAVEME", 55.5, "USD", "live"),
    ]
    holdings_service._saved_live_prices.clear()


def test_a_failed_batch_save_does_not_mark_prices_as_saved(monkeypatch):
    from backend import holdings_service, price_service

    holdings_service._saved_live_prices.clear()

    def boom(rows):
        raise RuntimeError("db down")

    monkeypatch.setattr(price_service, "cache_prices_bulk", boom)
    monkeypatch.setattr(holdings_service.db.session, "rollback", lambda: None)
    holdings_service._remember_live_prices({("stock", "SAVEME", "USD"): 55.5})
    assert holdings_service._saved_live_prices == set()


def _cash_with_balances(*rows):
    from datetime import date
    from types import SimpleNamespace

    from backend.models import HoldingValuation

    holding = SimpleNamespace(id=7, asset_type="cash", currency="USD", name="Checking")
    vals = [HoldingValuation(id=i + 1, holding_id=7, valuation_date=date(*d), value=v, currency="USD") for i, (d, v) in enumerate(rows)]
    return holding, vals


def test_backdated_expense_lowers_the_balance_the_account_shows_now():
    """An expense dated before the newest recorded balance must still reduce the current balance."""
    from datetime import date

    from backend.holdings_service import build_funding_valuation

    holding, vals = _cash_with_balances(((2026, 11, 1), 500.0), ((2026, 11, 10), 400.0))
    v = build_funding_valuation(holding, vals, 50.0, "USD", date(2026, 11, 5), "u", apply_to_current=True)
    # Recorded on its own date, from the balance then; every later balance moves down with it.
    assert v.valuation_date == date(2026, 11, 5)
    assert v.value == 450.0
    assert [x.value for x in vals] == [500.0, 350.0]
    assert v.balance_now == 350.0


def test_backdated_entry_before_the_first_balance_is_recorded_on_that_first_day():
    from datetime import date

    from backend.holdings_service import build_funding_valuation

    holding, vals = _cash_with_balances(((2026, 11, 10), 400.0))
    v = build_funding_valuation(holding, vals, 50.0, "USD", date(2026, 10, 1), "u", apply_to_current=True)
    assert v.valuation_date == date(2026, 11, 10)
    assert v.value == 350.0


def test_deleting_that_expense_puts_the_money_back_on_the_current_balance():
    from datetime import date

    from backend.holdings_service import build_deposit_valuation, build_funding_valuation

    holding, vals = _cash_with_balances(((2026, 11, 1), 500.0), ((2026, 11, 10), 400.0))
    spent = build_funding_valuation(holding, vals, 50.0, "USD", date(2026, 11, 5), "u", apply_to_current=True)
    spent.id = 3
    refund = build_deposit_valuation(holding, vals + [spent], 50.0, "USD", date(2026, 11, 15), "u", apply_to_current=True)
    assert refund.value == 400.0


def test_past_prices_uses_stored_rows_fetches_the_rest_in_parallel_and_saves_one_batch(monkeypatch):
    from datetime import date as _date
    from types import SimpleNamespace

    from backend import holdings_service, price_service

    cutoff = _date(2026, 10, 18)
    candidates = [
        {"asset_type": "stock", "symbol": "STORED", "currency": "USD"},
        {"asset_type": "stock", "symbol": "FETCHME", "currency": "USD"},
        {"asset_type": "stock", "symbol": "NOTFOUND", "currency": "USD"},
        {"asset_type": "commodity", "symbol": "GOLD", "currency": "USD"},
    ]
    fake_rows = [SimpleNamespace(asset_type="stock", symbol="STORED", currency="USD", price=10.0)]

    from unittest.mock import MagicMock

    fake_model = MagicMock()
    fake_model.query.filter.return_value.all.return_value = fake_rows
    monkeypatch.setattr(holdings_service, "PriceHistory", fake_model)
    fetched = []
    monkeypatch.setattr(
        price_service, "fetch_historical_price_uncached",
        lambda a, s, d, c: (fetched.append(s), (20.0, "yahoo") if s == "FETCHME" else (None, None))[1],
    )
    saved = []
    monkeypatch.setattr(price_service, "cache_prices_bulk", lambda rows: saved.append(list(rows)))
    price_service._historical_misses.clear()

    prices = holdings_service._past_prices(candidates, cutoff)

    assert prices == {("stock", "STORED", "USD"): 10.0, ("stock", "FETCHME", "USD"): 20.0}
    assert sorted(fetched) == ["FETCHME", "NOTFOUND"]  # the stored one and the metal are not fetched
    assert saved == [[("stock", "FETCHME", cutoff, 20.0, "USD", "yahoo")]]
    assert price_service._recently_missed(("stock", "NOTFOUND", cutoff, "USD"))
    assert price_service._recently_missed(("stock", "NOTFOUND", cutoff + timedelta(days=1), "USD"))
    price_service._historical_misses.clear()


def test_build_dashboard_same_stock_in_two_accounts_shows_once_in_movers():
    from unittest.mock import patch

    holdings_by_id = {}
    metrics = []
    for i, account in enumerate(["Zerodha", "Groww"], start=1):
        h = _holding(asset_type="stock")
        h.id = i
        h.symbol = "TITAN"
        holdings_by_id[i] = h
        metrics.append({
            "id": i, "asset_type": "stock", "country": "India", "currency": "INR", "account": account,
            "display_value": 1000.0 * i, "quantity": 10, "symbol": "TITAN", "name": "Titan", "current_price": 120.0,
        })

    with patch("backend.holdings_service._past_prices", side_effect=lambda cands, cutoff: {(c["asset_type"], c["symbol"], c["currency"]): 100.0 for c in cands}):
        result = build_dashboard(metrics, holdings_by_id)

    assert [m["symbol"] for m in result["top_gainers"]] == ["TITAN"]
    assert result["top_gainers"][0]["current_value"] == 3000.0


def test_build_funding_valuation_apply_to_current_takes_money_from_newest_balance():
    """A buy dated before the account's first balance used to see a balance of 0 and be refused."""
    cash = _holding(asset_type="cash")
    cash.id = 9
    valuations = [HoldingValuation(holding_id=9, user_id=cash.user_id, valuation_date=date(2026, 3, 1), value=5000.0, currency="USD")]
    val = build_funding_valuation(
        cash, valuations, amount=1200.0, amount_currency="USD", on_date=date(2020, 5, 15),
        acting_user_id=cash.user_id, require_funds=True, apply_to_current=True,
    )
    assert val.value == 3800.0
    assert val.valuation_date == date(2026, 3, 1)


def test_repair_moves_an_old_line_to_its_real_date_and_redoes_the_balances_after_it():
    from backend.holdings_service import repair_balance_history

    # Opening 500 on Nov 1; a 50 expense dated Nov 6 was typed in on Nov 10 (old logic: 450 on Nov 10),
    # then a 20 expense typed in on Nov 12 for Nov 8 (430 on Nov 12). Newest balance is 430.
    holding, vals = _cash_with_balances(((2026, 11, 1), 500.0), ((2026, 11, 10), 450.0), ((2026, 11, 12), 430.0))
    for i, v in enumerate(vals, start=1):
        v.id = i
    changes = repair_balance_history(vals, [(date(2026, 11, 6), -50.0), (date(2026, 11, 8), -20.0)])
    ordered = sorted(vals, key=lambda v: (v.valuation_date, v.id))
    assert [(v.valuation_date, v.value) for v in ordered] == [
        (date(2026, 11, 1), 500.0), (date(2026, 11, 6), 450.0), (date(2026, 11, 8), 430.0),
    ]
    assert ordered[-1].value == 430.0  # the balance shown now does not move
    assert len(changes) == 2


def test_repair_leaves_a_correct_history_alone():
    from backend.holdings_service import repair_balance_history

    holding, vals = _cash_with_balances(((2026, 11, 1), 500.0), ((2026, 11, 6), 450.0))
    for i, v in enumerate(vals, start=1):
        v.id = i
    assert repair_balance_history(vals, [(date(2026, 11, 6), -50.0)]) == []
