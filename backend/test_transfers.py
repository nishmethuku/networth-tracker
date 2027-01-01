"""Transfers between two cash accounts, against a REAL Postgres (local-only guard)."""
from datetime import date

import pytest

from backend import test_tenant_isolation as tenant
from backend.test_categories_and_entry_edit import a, b, balance, cash_account
from backend.test_tenant_isolation import DB_URL, _is_local

client = tenant.client

pytestmark = pytest.mark.skipif(
    not DB_URL or not _is_local(DB_URL),
    reason="set TENANT_TEST_DATABASE_URL to a local Postgres to run these tests",
)


def cash_account_today(client, name, amount):
    """Opening balance dated today, as when a person adds an account in the app."""
    r = a(client, "post", "/holdings", {"asset_type": "cash", "name": name, "country": "United States", "account": "Bank", "currency": "USD"})
    hid = r.get_json()["id"]
    r = a(client, "post", f"/holdings/{hid}/valuations", {"valuation_date": date.today().isoformat(), "value": amount})
    assert r.status_code == 201, r.get_json()
    return hid


def move(client, src, dst, amount, **extra):
    return a(client, "post", "/transfers", {"from_holding_id": src, "to_holding_id": dst, "amount": amount, **extra})


def test_transfer_moves_money_and_can_be_undone(client):
    src, dst = cash_account(client, "T Checking", 500), cash_account(client, "T Savings", 100)
    r = move(client, src, dst, 150, note="rainy day")
    assert r.status_code == 201, r.get_json()
    tid = r.get_json()["transfer"]["id"]
    assert balance(client, src) == 350
    assert balance(client, dst) == 250
    listed = a(client, "get", "/transfers").get_json()
    assert any(t["id"] == tid and t["from_name"] == "T Checking" and t["to_name"] == "T Savings" for t in listed)
    # Not spending or income.
    entries = a(client, "get", "/budget/entries").get_json()
    rows = entries["items"] if isinstance(entries, dict) and "items" in entries else entries
    assert not any(e.get("amount") == 150 for e in rows)
    assert a(client, "delete", f"/transfers/{tid}").status_code == 200
    assert balance(client, src) == 500
    assert balance(client, dst) == 100
    assert not any(t["id"] == tid for t in a(client, "get", "/transfers").get_json())


def test_transfer_validation(client):
    src, dst = cash_account(client, "V One", 100), cash_account(client, "V Two", 0)
    assert move(client, src, src, 5).status_code == 400
    assert move(client, src, dst, 0).status_code == 400
    assert move(client, src, dst, -3).status_code == 400
    assert move(client, src, dst, 5, transfer_date="2999-01-01").status_code == 400
    assert a(client, "post", "/transfers", {"from_holding_id": src, "amount": 5}).status_code == 400
    stock = a(client, "post", "/holdings", {"asset_type": "stock", "name": "Zed", "country": "United States", "account": "Brokerage", "currency": "USD", "ticker": "ZED"})
    if stock.status_code == 201:
        assert move(client, src, stock.get_json()["id"], 5).status_code == 400
    assert balance(client, src) == 100


def test_other_user_cannot_use_or_undo_a_transfer(client):
    src, dst = cash_account(client, "P One", 100), cash_account(client, "P Two", 0)
    tid = move(client, src, dst, 40).get_json()["transfer"]["id"]
    assert b(client, "get", "/transfers").get_json() == []
    assert b(client, "delete", f"/transfers/{tid}").status_code in (403, 404)
    assert b(client, "post", "/transfers", {"from_holding_id": src, "to_holding_id": dst, "amount": 1}).status_code in (403, 404)
    assert balance(client, src) == 60


def test_card_payment_from_savings_lowers_the_savings_balance(client):
    savings = cash_account(client, "Pay Savings", 1000)
    r = a(client, "post", "/liabilities", {"name": "Pay Visa", "liability_type": "credit_card", "currency": "USD", "current_balance": 400})
    assert r.status_code == 201, r.get_json()
    card = r.get_json()["id"]
    r = a(client, "post", f"/liabilities/{card}/payments", {"amount": 150, "funding_source_holding_id": savings})
    assert r.status_code == 201, r.get_json()
    assert balance(client, savings) == 850
    owed = next(x for x in a(client, "get", "/liabilities").get_json() if x["id"] == card)["current_balance"]
    assert owed == 250


def test_two_debits_on_the_same_day_both_come_out_of_the_balance(client):
    # A card payment and then a transfer, both dated today, from the same account: the second must
    # start from the balance the first left, not from the older opening balance.
    savings, other = cash_account_today(client, "Day Savings", 1000), cash_account_today(client, "Day Checking", 500)
    card = a(client, "post", "/liabilities", {"name": "Day Visa", "liability_type": "credit_card", "currency": "USD", "current_balance": 400}).get_json()["id"]
    assert a(client, "post", f"/liabilities/{card}/payments", {"amount": 150, "funding_source_holding_id": savings}).status_code == 201
    assert move(client, savings, other, 200).status_code == 201
    assert balance(client, savings) == 650
    assert balance(client, other) == 700


def test_valuation_row_can_be_edited(client):
    hid = cash_account_today(client, "Edit Row", 500)
    vals = a(client, "get", f"/holdings/{hid}/valuations").get_json()
    vid = vals[0]["id"]
    r = a(client, "put", f"/valuations/{vid}", {"value": 650, "valuation_date": date.today().isoformat()})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["value"] == 650
    assert a(client, "get", f"/holdings/{hid}/valuations").get_json()[0]["value"] == 650
    assert a(client, "put", f"/valuations/{vid}", {"valuation_date": "nope"}).status_code == 400
    assert a(client, "put", f"/valuations/{vid}", {"value": ""}).status_code == 400
    # Text must be rejected, not quietly saved as 0.
    assert a(client, "put", f"/valuations/{vid}", {"value": "abc"}).status_code == 400
    assert a(client, "get", f"/holdings/{hid}/valuations").get_json()[0]["value"] == 650


def test_other_user_cannot_edit_a_valuation_row(client):
    from backend.test_categories_and_entry_edit import b

    hid = cash_account_today(client, "Not Yours", 500)
    vid = a(client, "get", f"/holdings/{hid}/valuations").get_json()[0]["id"]
    assert b(client, "put", f"/valuations/{vid}", {"value": 1}).status_code in (403, 404)
    assert a(client, "get", f"/holdings/{hid}/valuations").get_json()[0]["value"] == 500


def test_alert_target_can_be_edited_and_goal_edit_is_owner_only(client):
    from backend.test_categories_and_entry_edit import b

    r = a(client, "post", "/alerts", {"alert_type": "net_worth_above", "threshold": 1000, "currency": "USD"})
    assert r.status_code == 201, r.get_json()
    aid = r.get_json()["id"]
    r = a(client, "put", f"/alerts/{aid}", {"threshold": 2500})
    assert r.status_code == 200 and r.get_json()["threshold"] == 2500
    assert a(client, "put", f"/alerts/{aid}", {"threshold": 0}).status_code == 400
    assert b(client, "put", f"/alerts/{aid}", {"threshold": 5}).status_code in (403, 404)

def test_account_less_holdings_can_be_created_without_an_account(client):
    for kind in ("real_estate", "fixed_deposit", "ppf", "epf"):
        r = a(client, "post", "/holdings", {"asset_type": kind, "name": f"No Acct {kind}", "country": "India", "account": "", "currency": "INR"})
        assert r.status_code == 201, (kind, r.get_json())
    # A stock still needs an account.
    r = a(client, "post", "/holdings", {"asset_type": "stock", "name": "X", "symbol": "X", "country": "United States", "account": "", "currency": "USD"})
    assert r.status_code == 400
    assert "account" in r.get_json()["error"]


def test_cannot_sell_more_than_is_held(client):
    hid = a(client, "post", "/holdings", {"asset_type": "stock", "symbol": "MSFT", "name": "Oversell", "country": "United States", "account": "Broker", "currency": "USD"}).get_json()["id"]
    buy = {"transaction_type": "buy", "transaction_date": "2025-01-02", "quantity": 10, "price_per_unit": 100, "currency": "USD"}
    assert a(client, "post", f"/holdings/{hid}/transactions", buy).status_code == 201
    sell = {**buy, "transaction_type": "sell", "transaction_date": "2025-06-02", "quantity": 999}
    assert a(client, "post", f"/holdings/{hid}/transactions", sell).status_code == 400
    ok = a(client, "post", f"/holdings/{hid}/transactions", {**sell, "quantity": 4})
    assert ok.status_code == 201
    tid = ok.get_json()["id"]
    assert a(client, "put", f"/transactions/{tid}", {"quantity": 999}).status_code == 400
    assert a(client, "put", f"/transactions/{tid}", {"quantity": 10}).status_code == 200
    assert a(client, "get", f"/holdings/{hid}").get_json()["quantity"] == 0


def test_cannot_move_or_pay_more_than_the_account_holds(client):
    src, dst = cash_account_today(client, "Small Checking", 100), cash_account_today(client, "Other Savings", 50)
    too_much = move(client, src, dst, 500)
    assert too_much.status_code == 400
    assert "Not enough" in too_much.get_json()["error"]
    assert balance(client, src) == 100 and balance(client, dst) == 50
    assert move(client, src, dst, 100).status_code == 201
    card = a(client, "post", "/liabilities", {"name": "Small Visa", "liability_type": "credit_card", "currency": "USD", "current_balance": 400}).get_json()["id"]
    assert a(client, "post", f"/liabilities/{card}/payments", {"amount": 300, "funding_source_holding_id": src}).status_code == 400
    assert a(client, "post", f"/liabilities/{card}/payments", {"amount": 30, "funding_source_holding_id": dst}).status_code == 201


def test_transfer_can_be_cleared_after_one_of_its_accounts_is_deleted(client):
    src, dst = cash_account_today(client, "Gone Checking", 300), cash_account_today(client, "Gone Savings", 20)
    tid = move(client, src, dst, 100).get_json()["transfer"]["id"]
    assert a(client, "delete", f"/holdings/{src}").status_code == 200
    r = a(client, "delete", f"/transfers/{tid}")
    assert r.status_code == 200, r.get_json()
    assert all(t["id"] != tid for t in a(client, "get", "/transfers").get_json())
    assert balance(client, dst) == 120


def test_deleted_holding_can_be_restored_with_its_purchases(client):
    from backend.test_categories_and_entry_edit import b

    hid = a(client, "post", "/holdings", {"asset_type": "stock", "symbol": "MSFT", "name": "Restore Me", "country": "United States", "account": "Broker", "currency": "USD"}).get_json()["id"]
    keep = {"transaction_type": "buy", "transaction_date": "2025-01-02", "quantity": 10, "price_per_unit": 100, "currency": "USD"}
    first = a(client, "post", f"/holdings/{hid}/transactions", keep).get_json()["id"]
    second = a(client, "post", f"/holdings/{hid}/transactions", {**keep, "quantity": 5}).get_json()["id"]
    assert a(client, "delete", f"/transactions/{second}").status_code == 200  # removed on its own earlier
    assert a(client, "delete", f"/holdings/{hid}").status_code == 200
    assert a(client, "get", f"/holdings/{hid}").status_code == 404

    deleted = a(client, "get", "/holdings/deleted").get_json()
    assert hid in [d["id"] for d in deleted]
    assert b(client, "post", f"/holdings/{hid}/restore").status_code in (403, 404)

    assert a(client, "post", f"/holdings/{hid}/restore").status_code == 200
    back = a(client, "get", f"/holdings/{hid}").get_json()
    assert back["quantity"] == 10  # the earlier-deleted purchase stays deleted
    assert hid not in [d["id"] for d in a(client, "get", "/holdings/deleted").get_json()]
    assert a(client, "post", f"/holdings/{hid}/restore").status_code == 400
    assert first


def test_holding_can_be_removed_for_good_only_after_it_was_deleted(client):
    from backend.test_categories_and_entry_edit import b

    hid = a(client, "post", "/holdings", {"asset_type": "cash", "name": "Forever", "country": "United States", "account": "Bank", "currency": "USD"}).get_json()["id"]
    a(client, "post", f"/holdings/{hid}/valuations", {"valuation_date": date.today().isoformat(), "value": 10})
    assert a(client, "delete", f"/holdings/{hid}/permanent").status_code == 400  # not deleted yet
    assert a(client, "delete", f"/holdings/{hid}").status_code == 200
    assert b(client, "delete", f"/holdings/{hid}/permanent").status_code in (403, 404)
    assert a(client, "delete", f"/holdings/{hid}/permanent").status_code == 200
    assert hid not in [d["id"] for d in a(client, "get", "/holdings/deleted").get_json()]
    assert a(client, "post", f"/holdings/{hid}/restore").status_code == 404


def test_test_email_says_plainly_when_email_is_not_set_up(client, monkeypatch):
    from backend import email_service

    monkeypatch.setattr(email_service, "RESEND_API_KEY", None)
    r = a(client, "post", "/alerts/test-email", {})
    assert r.status_code == 400
    assert "not set up" in r.get_json()["error"]


def test_test_email_sends_when_configured(client, monkeypatch):
    from backend import alert_service, email_service

    monkeypatch.setattr(email_service, "RESEND_API_KEY", "key")
    monkeypatch.setattr(alert_service, "_user_email", lambda uid: "me@example.com")
    sent = []
    monkeypatch.setattr(email_service, "send", lambda to, subject, html, attachments=None: sent.append(to) or True)
    r = a(client, "post", "/alerts/test-email", {})
    assert r.status_code == 200, r.get_json()
    assert sent == ["me@example.com"]


def test_deleted_transaction_can_be_restored_but_not_into_an_oversell(client):
    h = a(client, "post", "/holdings", {"asset_type": "stock", "symbol": "UNDO1", "name": "UNDO1", "country": "United States", "account": "U", "currency": "USD"}).get_json()["id"]
    buy = {"transaction_type": "buy", "transaction_date": "2025-01-02", "quantity": 10, "price_per_unit": 100, "currency": "USD"}
    buy_id = a(client, "post", f"/holdings/{h}/transactions", buy).get_json()["id"]
    sell_id = a(client, "post", f"/holdings/{h}/transactions", {**buy, "transaction_type": "sell", "transaction_date": "2025-06-02", "quantity": 4}).get_json()["id"]
    # Delete the sale, then bring it back.
    assert a(client, "delete", f"/transactions/{sell_id}").status_code == 200
    assert a(client, "post", f"/transactions/{sell_id}/restore", {}).status_code == 200
    assert a(client, "post", f"/transactions/{sell_id}/restore", {}).status_code == 400  # already restored
    # Delete both; restoring the sale before the purchase would oversell.
    a(client, "delete", f"/transactions/{sell_id}")
    a(client, "delete", f"/transactions/{buy_id}")
    r = a(client, "post", f"/transactions/{sell_id}/restore", {})
    assert r.status_code == 400 and "more than you hold" in r.get_json()["error"]
    assert a(client, "post", f"/transactions/{buy_id}/restore", {}).status_code == 200
    assert a(client, "post", f"/transactions/{sell_id}/restore", {}).status_code == 200


def test_undo_window_check_handles_timezone_aware_dates():
    from datetime import datetime, timedelta, timezone

    from backend.app import _deleted_too_long_ago

    now = datetime.now(timezone.utc)
    assert _deleted_too_long_ago(now - timedelta(days=1)) is False
    assert _deleted_too_long_ago(now - timedelta(days=31)) is True
    assert _deleted_too_long_ago(datetime.utcnow() - timedelta(days=1)) is False


def test_failed_historical_price_lookup_is_not_retried_right_away(monkeypatch):
    from datetime import date

    from backend import price_service

    calls = []
    monkeypatch.setattr(price_service, "get_historical_price_from_yahoo", lambda s, d: calls.append(s))
    monkeypatch.setattr(price_service, "get_historical_price_from_finnhub", lambda s, d: None)
    monkeypatch.setattr(price_service.PriceHistory, "query", type("Q", (), {"filter_by": lambda self, **k: type("R", (), {"first": lambda self: None})()})())
    assert price_service.get_historical_price("stock", "NOSUCH", date(2026, 1, 2), "INR") is None
    assert price_service.get_historical_price("stock", "NOSUCH", date(2026, 1, 2), "INR") is None
    assert len(calls) == 1


def test_transactions_can_be_filtered_by_account(client):
    buy = {"transaction_type": "buy", "transaction_date": "2025-01-02", "quantity": 1, "price_per_unit": 10, "currency": "USD"}
    for symbol, account in (("AAA", "Alpha Broker"), ("BBB", "Beta Broker")):
        hid = a(client, "post", "/holdings", {"asset_type": "stock", "symbol": symbol, "name": f"Filter {symbol}", "country": "United States", "account": account, "currency": "USD"}).get_json()["id"]
        assert a(client, "post", f"/holdings/{hid}/transactions", buy).status_code == 201
    everything = a(client, "get", "/transactions").get_json()
    only_alpha = a(client, "get", "/transactions?account=alpha%20broker").get_json()
    assert {t["holding_symbol"] for t in only_alpha} == {"AAA"}
    assert {"AAA", "BBB"} <= {t["holding_symbol"] for t in everything}


def test_transaction_log_lists_balance_updates_for_cash_accounts(client):
    hid = cash_account_today(client, "Log Savings", 500)
    everything = a(client, "get", "/transactions").get_json()
    rows = [t for t in everything if t["holding_id"] == hid]
    assert rows and rows[0]["transaction_type"] == "balance_update"
    assert rows[0]["price_per_unit"] == 500
    only_cash = a(client, "get", "/transactions?asset_type=stock").get_json()
    assert all(t["holding_id"] != hid for t in only_cash)
    paged = a(client, "get", "/transactions?page=1&per_page=5").get_json()
    assert paged["total"] >= 1


def test_transaction_log_includes_income_expenses_and_transfers(client):
    src = cash_account_today(client, "Flow Checking", 300)
    dst = cash_account_today(client, "Flow Savings", 0)
    assert move(client, src, dst, 50).status_code == 201
    today = date.today().isoformat()
    for kind, amount, category in (("income", 900, "paycheck"), ("expense", 12, "food")):
        r = a(client, "post", "/budget/entries", {"entry_type": kind, "entry_date": today, "amount": amount, "currency": "USD", "category": category, "description": f"flow {kind}"})
        assert r.status_code == 201, r.get_json()
    kinds = {t["transaction_type"] for t in a(client, "get", "/transactions").get_json()}
    assert {"income", "expense", "transfer", "balance_update"} <= kinds
    only = a(client, "get", "/transactions?asset_type=expense").get_json()
    assert only and {t["transaction_type"] for t in only} == {"expense"}
    only = a(client, "get", "/transactions?asset_type=transfer").get_json()
    assert {t["transaction_type"] for t in only} == {"transfer"}


def test_transaction_pages_walk_every_entry_once_newest_first(client):
    for n in range(7):
        r = a(client, "post", "/budget/entries", {"entry_type": "expense", "entry_date": f"2024-03-{10 + n:02d}", "amount": 5 + n, "currency": "USD", "category": "food", "description": f"pagewalk {n}"})
        assert r.status_code == 201, r.get_json()
    seen, dates = [], []
    for page in (1, 2, 3):
        got = a(client, "get", f"/transactions?asset_type=expense&search=pagewalk&page={page}&per_page=3").get_json()
        assert got["total"] == 7 and got["total_pages"] == 3
        seen += [t["id"] for t in got["items"]]
        dates += [t["transaction_date"] for t in got["items"]]
    assert len(seen) == 7 and len(set(seen)) == 7
    assert dates == sorted(dates, reverse=True)


def test_statement_events_and_card_filter(client):
    """The account statement lists what used the account; the Transactions card filter answers."""
    bank = cash_account_today(client, "Stmt Bank", 500)
    other = cash_account_today(client, "Stmt Other", 100)
    assert move(client, bank, other, 40).status_code == 201
    events = a(client, "get", f"/holdings/{bank}/statement-events").get_json()
    assert [(e["description"], e["amount"]) for e in events if e["description"].startswith("Transfer")] == [("Transfer to Stmt Other", -40.0)]
    assert a(client, "get", "/transactions?asset_type=card").status_code == 200


def test_card_history_lists_charges_and_payments_with_paid_from(client):
    from backend.test_categories_and_entry_edit import entry

    savings = cash_account(client, "Hist Savings", 1000)
    card = a(client, "post", "/liabilities", {"name": "Hist Visa", "liability_type": "credit_card", "currency": "USD", "current_balance": 0}).get_json()["id"]
    entry(client, amount=40, description="Lunch", charge_liability_id=card)
    assert a(client, "post", f"/liabilities/{card}/payments", {"amount": 25, "funding_source_holding_id": savings, "payment_date": "2026-12-01"}).status_code == 201
    rows = a(client, "get", f"/liabilities/{card}/history").get_json()
    assert {(r["kind"], r["amount"], r["paid_from"]) for r in rows} == {("charge", 40.0, None), ("payment", 25.0, "Hist Savings")}
    assert next(r for r in rows if r["kind"] == "charge")["description"] == "Lunch"


def test_transactions_lists_expenses_under_their_account_with_paid_from_and_cents(client):
    from backend.test_categories_and_entry_edit import entry

    bank = cash_account_today(client, "Paid Bank", 500)
    entry(client, amount=15.25, description="Monthly fee", funding_source_holding_id=bank, entry_date="2026-12-06")
    rows = a(client, "get", "/transactions?account=bank").get_json()
    expense = next(r for r in rows if r["transaction_type"] == "expense")
    assert (expense["price_per_unit"], expense["paid_from"], expense["notes"]) == (15.25, "Paid Bank", "Monthly fee")


def test_statement_events_offer_buys_so_history_can_name_them(client):
    bank = cash_account_today(client, "Buy Bank", 5000)
    stock = a(client, "post", "/holdings", {"asset_type": "stock", "name": "Acme", "symbol": "ACME", "country": "United States", "account": "Brk", "currency": "USD"}).get_json()["id"]
    r = a(client, "post", f"/holdings/{stock}/transactions", {"transaction_type": "buy", "transaction_date": "2026-11-17", "quantity": 10, "price_per_unit": 25, "funding_source_holding_id": bank})
    assert r.status_code == 201, r.get_json()
    events = a(client, "get", f"/holdings/{bank}/statement-events").get_json()
    assert ("Bought 10 ACME", -250.0, "2026-11-17") in [(e["description"], e["amount"], e["date"]) for e in events]


def test_transactions_balance_rows_carry_what_they_changed(client):
    bank = cash_account_today(client, "Change Bank", 500)
    assert a(client, "post", f"/holdings/{bank}/valuations", {"valuation_date": date.today().isoformat(), "value": 460}).status_code == 201
    rows = a(client, "get", "/transactions?account=bank").get_json()
    changes = [r["change"] for r in rows if r["holding_id"] == bank]
    assert -40.0 in changes and None in changes


def test_backdated_expense_shifts_later_balances_and_delete_puts_them_back(client):
    from backend.test_categories_and_entry_edit import balance, entry

    hid = a(client, "post", "/holdings", {"asset_type": "cash", "name": "Shift Bank", "country": "United States", "account": "Bank", "currency": "USD"}).get_json()["id"]
    for day, value in (("2026-11-01", 500), ("2026-11-20", 400)):
        assert a(client, "post", f"/holdings/{hid}/valuations", {"valuation_date": day, "value": value}).status_code == 201
    made = entry(client, amount=50, funding_source_holding_id=hid, entry_date="2026-11-10")
    rows = {r["valuation_date"]: r["value"] for r in a(client, "get", f"/holdings/{hid}/valuations").get_json()}
    assert rows == {"2026-11-01": 500.0, "2026-11-10": 450.0, "2026-11-20": 350.0}
    assert balance(client, hid) == 350.0
    assert a(client, "delete", f"/budget/entries/{made['id']}?reverse=true").status_code == 200
    assert balance(client, hid) == 400.0
    rows = {(r["valuation_date"], r["notes"]): r["value"] for r in a(client, "get", f"/holdings/{hid}/valuations").get_json()}
    assert rows[("2026-11-20", None)] == 400.0


def test_expense_history_line_is_named_after_its_category(client):
    from backend.test_categories_and_entry_edit import entry

    bank = cash_account_today(client, "Named Bank", 300)
    entry(client, amount=23, category="food", description="Lunch", funding_source_holding_id=bank, entry_date=date.today().isoformat())
    notes = [r["notes"] for r in a(client, "get", f"/holdings/{bank}/valuations").get_json()]
    assert "food: Lunch" in notes


def test_holding_with_no_account_name_is_filtered_by_its_own_name(client):
    hid = a(client, "post", "/holdings", {"asset_type": "real_estate", "name": "Lake House Plot", "country": "India", "account": "", "currency": "INR"}).get_json()["id"]
    assert a(client, "post", f"/holdings/{hid}/valuations", {"valuation_date": "2026-11-01", "value": 5000000, "currency": "INR"}).status_code in (200, 201)
    rows = a(client, "get", "/transactions?account=lake%20house%20plot").get_json()
    assert rows and all(r["holding_id"] == hid for r in rows)
    assert not [r for r in a(client, "get", "/transactions?account=nothing%20like%20this").get_json()]


def test_card_payment_shows_on_transactions_account_history_and_card_history(client):
    bank = cash_account_today(client, "Pay Source", 900)
    card = a(client, "post", "/liabilities", {"name": "Bill Visa", "liability_type": "credit_card", "currency": "USD", "current_balance": 400}).get_json()["id"]
    r = a(client, "post", f"/liabilities/{card}/payments", {"amount": 150, "funding_source_holding_id": bank, "payment_date": date.today().isoformat()})
    assert r.status_code == 201, r.get_json()
    # The card filter lists the payment with the card's name and the account it came from.
    rows = a(client, "get", "/transactions?asset_type=card").get_json()
    pay = next(x for x in rows if x["holding_name"] == "Payment to Bill Visa")
    assert (pay["price_per_unit"], pay["paid_from"]) == (150, "Pay Source")
    # All types lists it too, and so does the paying account's filter.
    assert any(x["holding_name"] == "Payment to Bill Visa" for x in a(client, "get", "/transactions").get_json())
    assert any(x["holding_name"] == "Payment to Bill Visa" for x in a(client, "get", "/transactions?account=bank").get_json())
    # The paying account's own history names the line after the card.
    events = a(client, "get", f"/holdings/{bank}/statement-events").get_json()
    assert any(e["description"] == "Payment to Bill Visa" and e["amount"] == -150 for e in events)
    vals = a(client, "get", f"/holdings/{bank}/valuations").get_json()
    assert any(v["notes"] == "Payment to Bill Visa" for v in vals)


def test_deleting_a_bank_line_takes_its_change_out_of_the_balances_after_it(client):
    bank = cash_account_today(client, "Delete Line", 1000)
    a(client, "post", f"/holdings/{bank}/valuations", {"valuation_date": "2099-01-05", "value": 900, "currency": "USD", "notes": "first"})
    mid = a(client, "post", f"/holdings/{bank}/valuations", {"valuation_date": "2099-01-10", "value": 700, "currency": "USD", "notes": "wrong one"}).get_json()["id"]
    a(client, "post", f"/holdings/{bank}/valuations", {"valuation_date": "2099-01-20", "value": 650, "currency": "USD", "notes": "later"})
    assert a(client, "delete", f"/valuations/{mid}").status_code == 200
    rows = sorted(a(client, "get", f"/holdings/{bank}/valuations").get_json(), key=lambda v: (v["valuation_date"], v["id"]))
    after = [(r["valuation_date"], r["value"]) for r in rows if r["valuation_date"] >= "2099-01-05"]
    # The -200 line is gone, so the later line is 850 (900 - 50), not 650.
    assert after[-1] == ("2099-01-20", 850)


def test_editing_a_bank_line_balance_moves_the_balances_after_it(client):
    bank = cash_account_today(client, "Edit Line", 1000)
    a(client, "post", f"/holdings/{bank}/valuations", {"valuation_date": "2099-02-05", "value": 900, "currency": "USD", "notes": "first"})
    mid = a(client, "post", f"/holdings/{bank}/valuations", {"valuation_date": "2099-02-10", "value": 700, "currency": "USD", "notes": "edit me"}).get_json()["id"]
    a(client, "post", f"/holdings/{bank}/valuations", {"valuation_date": "2099-02-20", "value": 650, "currency": "USD", "notes": "later"})
    assert a(client, "put", f"/valuations/{mid}", {"value": 800}).status_code == 200
    rows = sorted(a(client, "get", f"/holdings/{bank}/valuations").get_json(), key=lambda v: (v["valuation_date"], v["id"]))
    tail = [(r["valuation_date"], r["value"]) for r in rows if r["valuation_date"] >= "2099-02-05"]
    # The edited line is 800 now; the line after it still drops by 50, so it is 750, not 650.
    assert tail == [("2099-02-05", 900), ("2099-02-10", 800), ("2099-02-20", 750)]


def test_deleting_a_purchase_can_put_the_money_back_into_a_chosen_account(client):
    bank = cash_account_today(client, "Refund Bank", 1000)
    stock = a(client, "post", "/holdings", {"asset_type": "stock", "name": "Refund Co", "symbol": "RFND", "country": "United States", "account": "Brk", "currency": "USD"}).get_json()["id"]
    tx = a(client, "post", f"/holdings/{stock}/transactions", {
        "transaction_type": "buy", "transaction_date": date.today().isoformat(), "quantity": 2, "price_per_unit": 100,
        "fees": 5, "currency": "USD", "funding_source_holding_id": bank,
    }).get_json()["id"]
    assert balance(client, bank) == 795
    res = a(client, "delete", f"/transactions/{tx}?refund_holding_id={bank}")
    assert res.status_code == 200
    assert balance(client, bank) == 1000
