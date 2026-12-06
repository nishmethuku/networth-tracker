"""
SQLAlchemy models for every table this app owns, mapped 1:1 onto the
Postgres schema (see supabase/migrations/*.sql for the original tables
and migrations/versions/*.py for everything added since via Flask-
Migrate). Flask connects with a direct/service-role Postgres connection,
so Postgres RLS is not the authorization boundary here -- backend/auth.py's
require_auth plus each route's own user_id/household_id query scoping is
(see README for the full reasoning).
"""
import uuid
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.dialects.postgresql import JSONB, UUID

db = SQLAlchemy()


class Household(db.Model):
    __tablename__ = "households"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.Text, nullable=False)
    owner_id = db.Column(UUID(as_uuid=True), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": str(self.id),
            "name": self.name,
            "owner_id": str(self.owner_id),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class HouseholdMember(db.Model):
    __tablename__ = "household_members"

    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), primary_key=True)
    role = db.Column(db.String(16), nullable=False, default="member")
    joined_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "household_id": str(self.household_id),
            "user_id": str(self.user_id),
            "role": self.role,
            "joined_at": self.joined_at.isoformat() if self.joined_at else None,
        }


class HouseholdInvite(db.Model):
    __tablename__ = "household_invites"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=False)
    invited_email = db.Column(db.Text, nullable=False)
    invited_by = db.Column(UUID(as_uuid=True), nullable=False)
    role = db.Column(db.String(16), nullable=False, default="editor")
    status = db.Column(db.String(16), nullable=False, default="pending")
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": str(self.id),
            "household_id": str(self.household_id),
            "invited_email": self.invited_email,
            "invited_by": str(self.invited_by),
            "role": self.role,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Holding(db.Model):
    __tablename__ = "holdings"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)

    asset_type = db.Column(db.String(32), nullable=False)
    symbol = db.Column(db.String(32))
    name = db.Column(db.String(128), nullable=False)
    country = db.Column(db.String(64), nullable=False)
    account = db.Column(db.String(64), nullable=False)
    institution = db.Column(db.String(128))
    currency = db.Column(db.String(8), nullable=False)

    interest_rate = db.Column(db.Float)
    maturity_date = db.Column(db.Date)

    # Recurring investment (SIP) tracking — optional, only meaningful for
    # quantity-based types. sip_frequency: 'weekly' | 'monthly' | 'quarterly'.
    sip_amount = db.Column(db.Numeric(18, 4, asdecimal=False))
    sip_frequency = db.Column(db.String(16))
    sip_start_date = db.Column(db.Date)

    is_private = db.Column(db.Boolean, nullable=False, default=False)
    notes = db.Column(db.Text)
    tags = db.Column(db.String(512))
    status = db.Column(db.String(16), nullable=False, default="active")

    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )
    deleted_at = db.Column(db.DateTime(timezone=True), nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id),
            "household_id": str(self.household_id) if self.household_id else None,
            "asset_type": self.asset_type,
            "symbol": self.symbol,
            "name": self.name,
            "country": self.country,
            "account": self.account,
            "institution": self.institution,
            "currency": self.currency,
            "interest_rate": self.interest_rate,
            "maturity_date": self.maturity_date.isoformat() if self.maturity_date else None,
            "sip_amount": self.sip_amount,
            "sip_frequency": self.sip_frequency,
            "sip_start_date": self.sip_start_date.isoformat() if self.sip_start_date else None,
            "is_private": self.is_private,
            "notes": self.notes,
            "tags": self.tags,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class HoldingTransaction(db.Model):
    __tablename__ = "holding_transactions"

    id = db.Column(db.BigInteger, primary_key=True)
    holding_id = db.Column(db.BigInteger, db.ForeignKey("holdings.id"), nullable=False)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    transaction_type = db.Column(db.String(8), nullable=False)  # buy | sell
    transaction_date = db.Column(db.Date, nullable=False)
    quantity = db.Column(db.Numeric(24, 8, asdecimal=False), nullable=False)
    price_per_unit = db.Column(db.Numeric(24, 8, asdecimal=False), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    fees = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False, default=0.0)
    notes = db.Column(db.Text)
    tags = db.Column(JSONB)
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)
    deleted_at = db.Column(db.DateTime(timezone=True), nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "holding_id": self.holding_id,
            "user_id": str(self.user_id),
            "transaction_type": self.transaction_type,
            "transaction_date": self.transaction_date.isoformat(),
            "quantity": self.quantity,
            "price_per_unit": self.price_per_unit,
            "currency": self.currency,
            "fees": self.fees,
            "notes": self.notes,
            "tags": self.tags or [],
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class HoldingValuation(db.Model):
    __tablename__ = "holding_valuations"

    id = db.Column(db.BigInteger, primary_key=True)
    holding_id = db.Column(db.BigInteger, db.ForeignKey("holdings.id"), nullable=False)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    valuation_date = db.Column(db.Date, nullable=False)
    value = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    notes = db.Column(db.Text)
    # The date of the purchase, expense or deposit that caused this balance. valuation_date keeps the
    # day the balance took effect (so running balances stay in order); this is what the user sees.
    event_date = db.Column(db.Date)
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "holding_id": self.holding_id,
            "user_id": str(self.user_id),
            "valuation_date": self.valuation_date.isoformat(),
            "event_date": self.event_date.isoformat() if self.event_date else None,
            "value": self.value,
            # What the account holds now, set when a backdated entry was just recorded (its own value is as of its date).
            "balance_now": getattr(self, "balance_now", None),
            "currency": self.currency,
            "notes": self.notes,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class PriceHistory(db.Model):
    __tablename__ = "price_history"

    id = db.Column(db.BigInteger, primary_key=True)
    asset_type = db.Column(db.String(32), nullable=False)
    symbol = db.Column(db.String(32), nullable=False)
    price_date = db.Column(db.Date, nullable=False)
    price = db.Column(db.Numeric(24, 8, asdecimal=False), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    source = db.Column(db.String(32))
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "asset_type": self.asset_type,
            "symbol": self.symbol,
            "price_date": self.price_date.isoformat(),
            "price": self.price,
            "currency": self.currency,
            "source": self.source,
        }


class ExchangeRate(db.Model):
    __tablename__ = "exchange_rates"

    id = db.Column(db.BigInteger, primary_key=True)
    base_currency = db.Column(db.String(8), nullable=False)
    quote_currency = db.Column(db.String(8), nullable=False)
    rate_date = db.Column(db.Date, nullable=False)
    rate = db.Column(db.Float, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "base_currency": self.base_currency,
            "quote_currency": self.quote_currency,
            "rate_date": self.rate_date.isoformat(),
            "rate": self.rate,
        }


class NetWorthSnapshot(db.Model):
    __tablename__ = "net_worth_snapshots"
    __table_args__ = (
        db.Index("net_worth_snapshots_user_date_idx", "user_id", "snapshot_date"),
        db.Index("net_worth_snapshots_household_date_idx", "household_id", "snapshot_date"),
    )

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=True)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)
    snapshot_date = db.Column(db.Date, nullable=False)
    total_net_worth = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    total_stock_value = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False, default=0.0)
    total_property_value = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False, default=0.0)
    total_profit_loss = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False, default=0.0)
    total_liabilities = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False, default=0.0)
    by_asset_type = db.Column(JSONB, nullable=False, default=dict)
    currency = db.Column(db.String(8), nullable=False, default="USD")
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id) if self.user_id else None,
            "household_id": str(self.household_id) if self.household_id else None,
            "snapshot_date": self.snapshot_date.isoformat(),
            "total_net_worth": self.total_net_worth,
            "total_stock_value": self.total_stock_value,
            "total_property_value": self.total_property_value,
            "total_profit_loss": self.total_profit_loss,
            "total_liabilities": self.total_liabilities,
            "by_asset_type": self.by_asset_type,
            "currency": self.currency,
        }


class PriceAlert(db.Model):
    __tablename__ = "price_alerts"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    holding_id = db.Column(db.BigInteger, db.ForeignKey("holdings.id"), nullable=True)
    symbol = db.Column(db.String(32))
    asset_type = db.Column(db.String(32))
    alert_type = db.Column(db.String(24), nullable=False)  # price_above | price_below | net_worth_above | net_worth_below
    threshold = db.Column(db.Float, nullable=False)
    currency = db.Column(db.String(8), nullable=False, default="USD")
    status = db.Column(db.String(16), nullable=False, default="active")
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)
    triggered_at = db.Column(db.DateTime(timezone=True))

    def to_dict(self):
        return {
            "id": self.id,
            "holding_id": self.holding_id,
            "symbol": self.symbol,
            "asset_type": self.asset_type,
            "alert_type": self.alert_type,
            "threshold": self.threshold,
            "currency": self.currency,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "triggered_at": self.triggered_at.isoformat() if self.triggered_at else None,
        }


class PushSubscription(db.Model):
    """A browser's Web Push subscription (one row per device/browser a user
    has enabled notifications on, not per user -- someone can have the app
    open on a phone and a laptop). endpoint is the push service URL the
    browser gave us; p256dh/auth are the per-subscription encryption keys
    required to encrypt a push payload for that endpoint. All three come
    straight from PushSubscription.toJSON() on the frontend."""

    __tablename__ = "push_subscriptions"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    endpoint = db.Column(db.Text, nullable=False, unique=True)
    p256dh = db.Column(db.Text, nullable=False)
    auth = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "endpoint": self.endpoint,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class EmailUnsubscribe(db.Model):
    __tablename__ = "email_unsubscribes"

    email = db.Column(db.Text, primary_key=True)
    unsubscribed_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "email": self.email,
            "unsubscribed_at": self.unsubscribed_at.isoformat() if self.unsubscribed_at else None,
        }


class BudgetEntry(db.Model):
    """A single income or expense entry — the Budget section's cash-flow
    ledger. Deliberately independent of Holding/net worth: logging a
    paycheck here never touches a cash holding automatically, so there's
    no risk of double-counting money you also track as a holding."""
    __tablename__ = "budget_entries"
    __table_args__ = (
        db.Index("budget_entries_user_date_idx", "user_id", "entry_date"),
        db.Index("budget_entries_household_date_idx", "household_id", "entry_date"),
    )

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)

    entry_type = db.Column(db.String(8), nullable=False)  # 'income' | 'expense'
    entry_date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    category = db.Column(db.String(32), nullable=False)
    description = db.Column(db.Text)
    is_private = db.Column(db.Boolean, nullable=False, default=False)

    # Recurring tracking (subscriptions, rent, etc.) — each logged entry can
    # flag itself as recurring; get_subscriptions() groups these by
    # (category, description) to build the Subscriptions & Bills view.
    is_recurring = db.Column(db.Boolean, nullable=False, default=False)
    recurring_frequency = db.Column(db.String(16))  # 'weekly' | 'monthly' | 'quarterly' | 'yearly'

    # Optional: this expense IS a payment on a liability (mortgage, loan,
    # credit card, ...) — logging it also reduces the linked liability's
    # balance (liability_service.apply_payment), so paying a bill down
    # doesn't separately require a manual liability edit. One-directional:
    # editing/deleting this entry later does not reverse the balance
    # change, same as a valuation-based holding's balance is never
    # auto-reconstructed from its history.
    linked_liability_id = db.Column(db.BigInteger, db.ForeignKey("liabilities.id"), nullable=True)

    # Optional: which holding this income is "for" -- e.g. a paycheck
    # logged here also credits a bank account you track (the mirror of
    # linked_liability_id/funding_source), or just tags the entry with a
    # brokerage account for record-keeping. Only a cash holding actually
    # gets its balance bumped (holdings_service.build_deposit_valuation);
    # any other type is a label only, since it has no storable balance to
    # add to. One-directional, same as linked_liability_id: editing/
    # deleting this entry later does not reverse a balance change.
    deposit_target_holding_id = db.Column(db.BigInteger, db.ForeignKey("holdings.id", ondelete="SET NULL"), nullable=True)

    # Where an expense was paid from, remembered so deleting the entry can
    # put the money back (DELETE /budget/entries/<id>?reverse=true).
    charged_liability_id = db.Column(db.BigInteger, db.ForeignKey("liabilities.id", ondelete="SET NULL"), nullable=True)
    funding_holding_id = db.Column(db.BigInteger, db.ForeignKey("holdings.id", ondelete="SET NULL"), nullable=True)

    # Set when the entry came from a linked bank, so syncing twice never
    # adds the same purchase twice.
    external_id = db.Column(db.String(128), nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id),
            "household_id": str(self.household_id) if self.household_id else None,
            "entry_type": self.entry_type,
            "entry_date": self.entry_date.isoformat(),
            "amount": self.amount,
            "currency": self.currency,
            "category": self.category,
            "description": self.description,
            "is_private": self.is_private,
            "is_recurring": self.is_recurring,
            "recurring_frequency": self.recurring_frequency,
            "linked_liability_id": self.linked_liability_id,
            "charged_liability_id": self.charged_liability_id,
            "funding_holding_id": self.funding_holding_id,
            "deposit_target_holding_id": self.deposit_target_holding_id,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class BudgetLimit(db.Model):
    """A monthly spending cap for one expense category — purely an in-app
    indicator (progress bar on the Budget page), no email alerting."""
    __tablename__ = "budget_limits"
    __table_args__ = (
        db.Index("budget_limits_user_category_idx", "user_id", "category"),
        db.Index("budget_limits_household_category_idx", "household_id", "category"),
    )

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)

    category = db.Column(db.String(32), nullable=False)
    monthly_limit = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    # When on, whatever was left unspent last month is added to this month's limit.
    rollover = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id),
            "household_id": str(self.household_id) if self.household_id else None,
            "category": self.category,
            "monthly_limit": self.monthly_limit,
            "currency": self.currency,
            "rollover": bool(self.rollover),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class BudgetCategory(db.Model):
    """A user-defined income/expense category, alongside the fixed preset
    list in budget_service.py (INCOME_CATEGORIES/EXPENSE_CATEGORIES) --
    lets someone add a category that doesn't fit a preset (e.g. "Pet
    care") instead of bucketing everything into Other. BudgetEntry.category
    stores the name directly as a plain string either way, so summaries/
    grouping/limits work on custom categories with no special-casing;
    the only place this table matters is validating a category exists
    before an entry can use it, and listing it back in /budget/categories."""
    __tablename__ = "budget_categories"
    __table_args__ = (
        db.Index("budget_categories_user_idx", "user_id"),
        db.Index("budget_categories_household_idx", "household_id"),
    )

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)

    entry_type = db.Column(db.String(8), nullable=False)  # 'income' | 'expense'
    name = db.Column(db.String(64), nullable=False)
    # Optional parent category (by name, preset or custom): one level of nesting only.
    parent = db.Column(db.String(64), nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id),
            "household_id": str(self.household_id) if self.household_id else None,
            "entry_type": self.entry_type,
            "name": self.name,
            "parent": self.parent,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class BudgetCategorySeed(db.Model):
    """Records that the default categories were copied into one person's (or one
    household's) own category list, so each is now a normal row they can rename,
    move or remove. One row per scope and entry type; absent means "not copied yet"."""
    __tablename__ = "budget_category_seeds"
    __table_args__ = (db.UniqueConstraint("scope_key", "entry_type", name="budget_category_seeds_scope_type_uq"),)

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id", ondelete="CASCADE"), nullable=True)
    # The household id, or "user:<id>" for a person's own list.
    scope_key = db.Column(db.String(64), nullable=False)
    entry_type = db.Column(db.String(8), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)


class AccountTransfer(db.Model):
    """A record that money moved from one cash account to another. The two balances are changed
    by ordinary valuation rows; this row is the receipt, so the move shows up as a transfer
    and is never counted as spending or income."""
    __tablename__ = "account_transfers"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False, index=True)
    from_holding_id = db.Column(db.BigInteger, db.ForeignKey("holdings.id", ondelete="SET NULL"), nullable=True)
    to_holding_id = db.Column(db.BigInteger, db.ForeignKey("holdings.id", ondelete="SET NULL"), nullable=True)
    # Names as they were, so the history still reads after an account is renamed or deleted.
    from_name = db.Column(db.String(128), nullable=False)
    to_name = db.Column(db.String(128), nullable=False)
    amount = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    transfer_date = db.Column(db.Date, nullable=False)
    note = db.Column(db.String(200))
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "from_holding_id": self.from_holding_id,
            "to_holding_id": self.to_holding_id,
            "from_name": self.from_name,
            "to_name": self.to_name,
            "amount": self.amount,
            "currency": self.currency,
            "transfer_date": self.transfer_date.isoformat(),
            "note": self.note,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class LiabilityPayment(db.Model):
    """A payment made on a liability (a credit card bill, a loan installment), kept so the
    card or loan can show its payment history. The balance itself is changed on the liability."""
    __tablename__ = "liability_payments"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False, index=True)
    liability_id = db.Column(db.BigInteger, db.ForeignKey("liabilities.id", ondelete="CASCADE"), nullable=False, index=True)
    amount = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    payment_date = db.Column(db.Date, nullable=False)
    # Name as it was, so the history still reads after the account is renamed or deleted.
    paid_from_name = db.Column(db.String(128))
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)


class Account(db.Model):
    """A user-registered account name (a brokerage, a bank account, a
    person's name -- whatever label holdings get grouped under), separate
    from Holding.account actually being used by anything yet. Lets an
    account be pre-registered (so it shows up in the account picker/filter
    before any holding uses it) and lets an empty one be deleted cleanly.
    Holding.account stores the name directly as a plain string either way
    (same relationship BudgetCategory has to BudgetEntry.category) -- an
    account that's actually in use by a holding is never deletable, but
    it's never required to have a row here either; the account-listing
    endpoint unions this table with whatever names Holding.account already
    has, so an old CSV-imported or manually-typed account still shows up
    even if it was never explicitly "added" here."""
    __tablename__ = "accounts"
    __table_args__ = (
        db.Index("accounts_user_idx", "user_id"),
        db.Index("accounts_household_idx", "household_id"),
    )

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)

    name = db.Column(db.String(64), nullable=False)

    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)
    deleted_at = db.Column(db.DateTime(timezone=True), nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id),
            "household_id": str(self.household_id) if self.household_id else None,
            "name": self.name,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Goal(db.Model):
    """A net worth target — purely an in-app progress indicator (a Dashboard
    card comparing target_amount against the already-fetched current net
    worth). No pace/rate projection is computed or stored here; that's what
    the What-If calculator is for, so this stays a simple target + optional
    date rather than duplicating that math."""
    __tablename__ = "goals"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)

    name = db.Column(db.String(120), nullable=False)
    target_amount = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    target_date = db.Column(db.Date, nullable=True)
    # Typed-in "saved so far" for a savings goal (a trip, a down payment). When
    # set, progress is measured against this instead of total net worth.
    saved_amount = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id),
            "name": self.name,
            "target_amount": self.target_amount,
            "currency": self.currency,
            "target_date": self.target_date.isoformat() if self.target_date else None,
            "saved_amount": self.saved_amount,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Remittance(db.Model):
    """One transfer of money to family or a person abroad (for example USD sent, INR received).
    A log only: it never changes a balance, so it is not counted as spending or income.
    amount_sent is the total that left the person's account including any fee."""
    __tablename__ = "remittances"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False, index=True)
    sent_date = db.Column(db.Date, nullable=False)
    recipient = db.Column(db.String(80), nullable=False)
    provider = db.Column(db.String(60))
    amount_sent = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    currency_sent = db.Column(db.String(8), nullable=False)
    amount_received = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    currency_received = db.Column(db.String(8), nullable=False)
    fee = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False, default=0)
    note = db.Column(db.String(200))
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        rate = (self.amount_received / self.amount_sent) if self.amount_sent else None
        return {
            "id": self.id,
            "sent_date": self.sent_date.isoformat(),
            "recipient": self.recipient,
            "provider": self.provider,
            "amount_sent": self.amount_sent,
            "currency_sent": self.currency_sent,
            "amount_received": self.amount_received,
            "currency_received": self.currency_received,
            "fee": self.fee or 0,
            "effective_rate": round(rate, 4) if rate is not None else None,
            "note": self.note,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class AllocationTarget(db.Model):
    """One row per asset type in a user's saved target allocation (from the
    Allocation Advisor's "Save as my target" button) — lets drift from that
    target be checked on demand (on-page-load) and, once the daily cron
    infrastructure is actually reachable, by the same alert-checking job
    that already handles price/net-worth alerts."""
    __tablename__ = "allocation_targets"
    __table_args__ = (
        db.UniqueConstraint("user_id", "asset_type", name="allocation_targets_user_asset_type_key"),
    )

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    asset_type = db.Column(db.String(32), nullable=False)
    target_pct = db.Column(db.Float, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id),
            "asset_type": self.asset_type,
            "target_pct": self.target_pct,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class Liability(db.Model):
    """A debt (mortgage, credit card, loan, ...) — subtracted from total
    assets to get true net worth. Shareable within a household the same way
    Holding is (household_id + is_private), since a mortgage is often joint."""
    __tablename__ = "liabilities"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)

    name = db.Column(db.String(128), nullable=False)
    liability_type = db.Column(db.String(32), nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    current_balance = db.Column(db.Numeric(18, 4, asdecimal=False), nullable=False)
    original_amount = db.Column(db.Numeric(18, 4, asdecimal=False))
    interest_rate = db.Column(db.Float)
    monthly_payment = db.Column(db.Numeric(18, 4, asdecimal=False))
    payment_due_date = db.Column(db.Date)
    notes = db.Column(db.Text)
    is_private = db.Column(db.Boolean, nullable=False, default=False)
    # Automatic monthly update (EMI method): interest is added and the
    # payment is taken off once a month until the loan is paid off.
    auto_update = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    remaining_months = db.Column(db.Integer)
    next_auto_date = db.Column(db.Date)

    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id),
            "household_id": str(self.household_id) if self.household_id else None,
            "auto_update": bool(self.auto_update),
            "remaining_months": self.remaining_months,
            "next_auto_date": self.next_auto_date.isoformat() if self.next_auto_date else None,
            "name": self.name,
            "liability_type": self.liability_type,
            "currency": self.currency,
            "current_balance": self.current_balance,
            "original_amount": self.original_amount,
            "interest_rate": self.interest_rate,
            "monthly_payment": self.monthly_payment,
            "payment_due_date": self.payment_due_date.isoformat() if self.payment_due_date else None,
            "notes": self.notes,
            "is_private": self.is_private,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class Milestone(db.Model):
    __tablename__ = "milestones"

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=True)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)
    threshold = db.Column(db.Float, nullable=False)
    currency = db.Column(db.String(8), nullable=False)
    achieved_date = db.Column(db.Date, nullable=False)
    acknowledged = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": str(self.user_id) if self.user_id else None,
            "household_id": str(self.household_id) if self.household_id else None,
            "threshold": self.threshold,
            "currency": self.currency,
            "achieved_date": self.achieved_date.isoformat(),
            "acknowledged": self.acknowledged,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class LinkedConnection(db.Model):
    """A bank or broker the user linked through a sync provider. The provider
    token is stored encrypted (see sync_service.TokenVault), never in plain text."""
    __tablename__ = "linked_connections"
    __table_args__ = (db.Index("linked_connections_user_idx", "user_id"),)

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    household_id = db.Column(UUID(as_uuid=True), db.ForeignKey("households.id"), nullable=True)
    provider = db.Column(db.String(32), nullable=False)
    kind = db.Column(db.String(8), nullable=False, default="bank")  # 'bank' | 'broker'
    external_id = db.Column(db.String(128), nullable=False)
    institution_name = db.Column(db.String(128))
    access_token_enc = db.Column(db.Text)
    cursor = db.Column(db.Text)
    status = db.Column(db.String(16), nullable=False, default="active")  # 'active' | 'error' | 'disconnected'
    last_synced_at = db.Column(db.DateTime(timezone=True))
    last_error = db.Column(db.Text)
    created_at = db.Column(db.DateTime(timezone=True), default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "provider": self.provider,
            "kind": self.kind,
            "institution_name": self.institution_name,
            "status": self.status,
            "last_synced_at": self.last_synced_at.isoformat() if self.last_synced_at else None,
            "last_error": self.last_error,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class AuditEvent(db.Model):
    """One entry in a person's security activity: something sensitive happened
    to their account (data exported or deleted, a bank linked, a household
    member added). Append-only from the app's point of view: nothing edits a
    row, and each person can only ever read their own. The address is stored
    coarsely (last part dropped) so the log helps spot a stranger without
    keeping a precise location."""

    __tablename__ = "audit_events"
    __table_args__ = (db.Index("audit_events_user_created_idx", "user_id", "created_at"),)

    id = db.Column(db.BigInteger, primary_key=True)
    user_id = db.Column(UUID(as_uuid=True), nullable=False)
    event_type = db.Column(db.String(48), nullable=False)
    detail = db.Column(db.String(200))
    ip = db.Column(db.String(45))
    user_agent = db.Column(db.String(200))
    request_id = db.Column(db.String(64))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        return {
            "id": self.id,
            "event_type": self.event_type,
            "detail": self.detail,
            "ip": self.ip,
            "user_agent": self.user_agent,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
