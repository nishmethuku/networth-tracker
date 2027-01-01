import logging
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import sentry_sdk
from flask import Flask, abort, g, jsonify, request
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_migrate import Migrate
from sentry_sdk.integrations.flask import FlaskIntegration
from sqlalchemy import func
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

# Configured before any local module import below, since several of them
# (utils.py in particular) log at import time — e.g. whether mftool
# initialized successfully. Without this, those early messages would fall
# back to logging's unconfigured "handler of last resort" (stderr,
# WARNING+ only, no timestamp/module name), so INFO-level import-time
# diagnostics would be silently dropped.
#
# JSON-formatted (via .logging_config.JSONFormatter) so Render's log search
# can filter/group by request_id, user_id, level, or module instead of
# grepping plain text — every field a log line carries is greppable on its
# own rather than buried in a formatted string.
from .logging_config import JSONFormatter  # noqa: E402

_log_handler = logging.StreamHandler()
_log_handler.setFormatter(JSONFormatter())
logging.basicConfig(level=logging.INFO, handlers=[_log_handler])

from . import price_service
from .account_registry_service import forget_account_if_unused
from .auth import require_auth
from .benchmark_service import get_benchmark_comparison
from .holdings_service import (
    QUANTITY_BASED_TYPES,
    TRANSACTION_TYPES,
    build_dashboard,
    build_deposit_valuation,
    build_funding_valuation,
    list_holdings_with_metrics,
    sells_more_than_held,
    to_summary,
    valuation_order,
)
from .household_service import (
    can_edit_household,
    get_member_household_ids,
    get_role,
)
from .income_service import get_income_summary
from .liability_service import (
    total_liabilities_display,
)
from .models import (
    AccountTransfer,
    BudgetEntry,
    Holding,
    HoldingTransaction,
    HoldingValuation,
    Liability,
    LiabilityPayment,
    PriceHistory,
    db,
)
from .routes import register_all
from .services import safe_float
from .sip_service import next_occurrences as next_sip_occurrences
from .sip_service import project_future_value as project_sip_future_value
from .tax_service import COST_BASIS_METHODS, TAX_DISCLAIMER, get_tax_summary

# Import lazy mftool getter — mf itself is always None now (see utils.py)
try:
    from .utils import MFTOOL_AVAILABLE, get_mf_instance
except (ImportError, AttributeError):
    MFTOOL_AVAILABLE = False

    def get_mf_instance():
        return None

SNAPSHOT_SECRET = os.environ.get("SNAPSHOT_SECRET")
DIGEST_SECRET = os.environ.get("DIGEST_SECRET") or SNAPSHOT_SECRET

logger = logging.getLogger("networth_tracker")

# Machine-readable codes for the standardized error shape. HTTPException
# subclasses not listed here fall back to their class name, slugified.
_ERROR_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "unprocessable",
    429: "rate_limited",
    500: "internal_error",
}


DELETED_HOLDING_DAYS = 30


def _deleted_too_long_ago(deleted_at):
    """True when deleted_at is older than the undo window. Postgres hands back timezone-aware
    values, so compare on naive UTC to avoid a TypeError."""
    if deleted_at.tzinfo is not None:
        deleted_at = deleted_at.astimezone(timezone.utc).replace(tzinfo=None)
    return deleted_at < datetime.utcnow() - timedelta(days=DELETED_HOLDING_DAYS)


def create_app():
    # Same "gracefully absent" pattern as every other optional integration
    # in this app (RESEND_API_KEY, GEMINI_API_KEY, ...): without SENTRY_DSN
    # set, this is a no-op — no error tracking, but nothing breaks either.
    # Called before Flask(__name__) so import-time errors in anything
    # imported below are captured too, not just request-time exceptions.
    sentry_dsn = os.environ.get("SENTRY_DSN")
    if sentry_dsn:
        sentry_sdk.init(
            dsn=sentry_dsn,
            integrations=[FlaskIntegration()],
            environment=os.environ.get("FLASK_ENV", "development"),
            # Error tracking only, not performance tracing — this is a
            # single free-tier Render instance for a personal app, and
            # trace sampling burns through Sentry's free-tier quota fast
            # for very little benefit at this scale.
            traces_sample_rate=0.0,
            send_default_pii=False,
        )

    app = Flask(__name__)

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is not set. This app requires a Postgres connection "
            "string (Supabase Project Settings → Database → Connection string)."
        )
    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024  # 8MB — plenty for a personal spreadsheet

    # Behind Render's proxy, request.remote_addr is the proxy, not the visitor,
    # so every user would share one rate-limit bucket. Render appends its own
    # entries to the END of X-Forwarded-For and keeps whatever the caller sent at
    # the front, so only the last few entries can be trusted. TRUSTED_PROXY_COUNT
    # says how many from the right to count (default 2 in production, 0 locally).
    # If the header is shorter than that, the address is left untouched.
    default_proxies = "2" if os.environ.get("FLASK_ENV") == "production" else "0"
    try:
        trusted_proxies = max(0, int(os.environ.get("TRUSTED_PROXY_COUNT", default_proxies)))
    except ValueError:
        trusted_proxies = 0
    if trusted_proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=trusted_proxies)

    db.init_app(app)
    Migrate(app, db)

    if os.environ.get("FLASK_ENV") == "production":
        if not os.environ.get("FRONTEND_URL"):
            # Falling back to "*" lets any website call this API from a
            # visitor's browser. Auth still protects the data, but the
            # setting is almost certainly an oversight, so say so loudly.
            logger.warning(
                "FRONTEND_URL is not set in production: CORS is open to every origin. "
                "Set FRONTEND_URL to your frontend's address (e.g. https://your-app.vercel.app)."
            )
        # The iOS and Android apps load the site from these built-in addresses,
        # so the browser rules must let them call the API as well.
        native_origins = ["capacitor://localhost", "https://localhost"]
        CORS(app, origins=[os.environ.get("FRONTEND_URL", "*"), *native_origins], expose_headers=["X-Request-ID"])
    else:
        CORS(app, expose_headers=["X-Request-ID"])

    # In-memory storage is per-process, not per-instance: gunicorn already
    # runs 2 worker processes (see Dockerfile), so even today, on a single
    # Render instance, "60 per minute" is actually up to 120/minute split
    # unevenly across whichever worker a request happens to land on — the
    # limit was never reliably enforced per-user to begin with. REDIS_URL
    # (optional — e.g. a free Upstash/Render Redis instance) gives every
    # worker (and every instance, if this ever scales horizontally) a
    # shared view of each caller's request count; unset, it falls back to
    # the same in-memory behavior as before rather than failing to start.
    redis_url = os.environ.get("REDIS_URL")
    limiter = Limiter(
        get_remote_address,
        app=app,
        default_limits=["60 per minute"],
        storage_uri=redis_url or "memory://",
        headers_enabled=True,
    )
    app.extensions["limiter"] = limiter

    # ---------------- HEALTH ----------------

    @app.route("/health", methods=["GET"])
    def health():
        # "commit" lets a post-deploy check confirm the NEW version (not the
        # one it replaced) is the one answering. Render sets
        # RENDER_GIT_COMMIT at runtime; it is simply absent elsewhere.
        commit = (os.environ.get("RENDER_GIT_COMMIT") or "")[:12] or None
        try:
            db.session.execute(db.text("SELECT 1"))
            return jsonify({"status": "ok", "commit": commit}), 200
        except Exception:
            return jsonify({"status": "degraded", "commit": commit}), 503

    # ---------------- REQUEST ID + STANDARDIZED ERRORS ----------------

    @app.before_request
    def _assign_request_id():
        g.request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())

    @app.after_request
    def _attach_request_id(response):
        response.headers["X-Request-ID"] = getattr(g, "request_id", "")
        return response

    @app.after_request
    def _security_headers(response):
        """Skips /internal/* — those are cron-triggered, never rendered by a
        browser (except /internal/unsubscribe, a one-click HTML page opened
        from an email; left out of scope here same as the rest of /internal).
        default-src 'none' rather than a script/style-permissive CSP: this
        backend only ever returns JSON, so there's nothing legitimate for a
        browser to load even in the edge case of someone navigating directly
        to an API URL."""
        if not request.path.startswith("/internal/"):
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            response.headers["Content-Security-Policy"] = "default-src 'none'"
        return response

    def _error_payload(message, status, code=None, details=None):
        return {
            "error": message,
            "code": code or _ERROR_CODES.get(status, "error"),
            "request_id": getattr(g, "request_id", None),
            "details": details,
        }

    @app.errorhandler(HTTPException)
    def _handle_http_exception(err):
        return jsonify(_error_payload(err.description or err.name, err.code)), err.code

    @app.errorhandler(Exception)
    def _handle_unexpected_exception(err):
        logger.exception("Unhandled exception (request_id=%s)", getattr(g, "request_id", None))
        if sentry_dsn:
            sentry_sdk.capture_exception(err)
        return jsonify(_error_payload("An unexpected error occurred", 500)), 500

    # ---------------- SCOPE / AUTHORIZATION HELPERS ----------------

    def scoped_holdings_query(household_id_param):
        """Base query for the caller's viewable holdings.
        No household_id param -> the caller's own holdings.
        household_id param -> that household's shared (non-private) holdings,
        visible to any member (owner/editor/viewer)."""
        if household_id_param:
            member_ids = get_member_household_ids(g.user_id)
            if household_id_param not in member_ids:
                abort(403, description="Not a member of this household")
            return Holding.query.filter(
                Holding.household_id == household_id_param,
                Holding.is_private == False,  # noqa: E712
                Holding.deleted_at.is_(None),
            )
        return Holding.query.filter(Holding.user_id == g.user_id, Holding.deleted_at.is_(None))

    def get_authorized_holding(holding_id, require_write=False):
        """Fetch a holding the caller may read (owner, or a household member
        with a non-private holding) or write (owner, or owner/editor role on
        a non-private holding -- private is enforced on writes too, or an
        editor could read-via-write: DELETE/PUT-with-is_private-false a
        holding they were never allowed to see)."""
        holding = Holding.query.get_or_404(holding_id)
        if holding.deleted_at is not None:
            abort(404)
        if str(holding.user_id) == str(g.user_id):
            return holding
        if holding.household_id:
            role = get_role(str(holding.household_id), g.user_id)
            if role and not holding.is_private:
                if require_write and role in ("owner", "editor"):
                    return holding
                if not require_write:
                    return holding
        abort(403)

    def scoped_liabilities_query(household_id_param):
        """Same shape as scoped_holdings_query, for liabilities."""
        if household_id_param:
            member_ids = get_member_household_ids(g.user_id)
            if household_id_param not in member_ids:
                abort(403, description="Not a member of this household")
            return Liability.query.filter(
                Liability.household_id == household_id_param, Liability.is_private == False  # noqa: E712
            )
        return Liability.query.filter(Liability.user_id == g.user_id)

    def get_authorized_liability(liability_id, require_write=False):
        liability = Liability.query.get_or_404(liability_id)
        if str(liability.user_id) == str(g.user_id):
            return liability
        if liability.household_id:
            role = get_role(str(liability.household_id), g.user_id)
            if role and not liability.is_private:
                if require_write and role in ("owner", "editor"):
                    return liability
                if not require_write:
                    return liability
        abort(403)

    def validate_household_id_for_write(household_id):
        if not household_id:
            return
        if not can_edit_household(household_id, g.user_id):
            abort(403, description="You need editor access to this household")

    def validate_household_reassignment(record_user_id, new_household_id):
        """For moving an existing record into a household (not just creating
        one there): the caller being able to edit the target household isn't
        enough on its own, or a shared editor could reassign someone else's
        record into an unrelated household that person never joined --
        exposing it to people with no relationship to its actual owner.
        The record's owner must already belong to the target household."""
        if not new_household_id:
            return
        validate_household_id_for_write(new_household_id)
        if str(new_household_id) not in get_member_household_ids(record_user_id):
            abort(403, description="That household doesn't include this record's owner")

    def require_ai_access(household_id_param):
        """AI features are restricted to owner/editor household roles. A
        caller viewing their own data (no household_id) always has access —
        there's no lesser role to check against."""
        if not household_id_param:
            return
        role = get_role(household_id_param, g.user_id)
        if role not in ("owner", "editor"):
            abort(403, description="AI features require owner or editor access to this household")

    def get_authorized_transaction(transaction_id, require_write=False):
        tx = HoldingTransaction.query.get_or_404(transaction_id)
        if tx.deleted_at is not None:
            abort(404)
        get_authorized_holding(tx.holding_id, require_write=require_write)
        return tx

    # ---------------- HOLDINGS ----------------

    @app.route("/holdings", methods=["POST"])
    @require_auth
    def create_holding():
        data = request.get_json(force=True)
        household_id = data.get("household_id")
        validate_household_id_for_write(household_id)

        # Real estate, fixed deposits, PPF and EPF do not sit in an account,
        # so the form sends a blank one; it must not count as missing.
        account_less = data.get("asset_type") in ("real_estate", "fixed_deposit", "ppf", "epf")
        if account_less and not data.get("account"):
            data["account"] = ""
        required = ("asset_type", "name", "country", "currency") + (() if account_less else ("account",))
        missing = [f for f in required if not data.get(f)]
        if missing:
            return jsonify({"error": f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} required"}), 400
        sip_frequency = data.get("sip_frequency")
        if sip_frequency and sip_frequency not in ("weekly", "monthly", "quarterly"):
            return jsonify({"error": "sip_frequency must be weekly, monthly, or quarterly"}), 400

        # Stray spaces would make "HDFC" and "HDFC " look like two different accounts.
        data["name"] = str(data["name"]).strip()
        data["account"] = str(data["account"]).strip()

        # A retry (a slow save pressed twice) must not create the same cash account again.
        if data["asset_type"] == "cash":
            same = scoped_holdings_query(household_id).filter(
                Holding.asset_type == "cash",
                func.lower(func.trim(Holding.name)) == data["name"].lower(),
                func.lower(func.trim(Holding.account)) == data["account"].lower(),
                Holding.currency == data["currency"],
            ).first()
            if same:
                return jsonify({"error": f"'{data['name']}' already exists in {data['account']}", "code": "duplicate_holding"}), 409

        holding = Holding(
            user_id=g.user_id,
            household_id=household_id,
            asset_type=data["asset_type"],
            symbol=data.get("symbol"),
            name=data["name"],
            country=data["country"],
            account=data["account"],
            institution=data.get("institution"),
            currency=data["currency"],
            interest_rate=data.get("interest_rate"),
            maturity_date=date.fromisoformat(data["maturity_date"]) if data.get("maturity_date") else None,
            sip_amount=data.get("sip_amount"),
            sip_frequency=sip_frequency,
            sip_start_date=date.fromisoformat(data["sip_start_date"]) if data.get("sip_start_date") else None,
            is_private=bool(data.get("is_private", False)),
            notes=data.get("notes"),
            tags=data.get("tags"),
        )
        db.session.add(holding)
        db.session.commit()
        return jsonify(holding.to_dict()), 201

    @app.route("/holdings", methods=["GET"])
    @require_auth
    def get_holdings():
        household_id_param = request.args.get("household_id")
        display_currency = request.args.get("currency", "USD").upper()
        query = scoped_holdings_query(household_id_param)

        asset_type = request.args.get("asset_type")
        if asset_type:
            query = query.filter(Holding.asset_type == asset_type)
        country = request.args.get("country")
        if country:
            query = query.filter(Holding.country == country)

        query = query.order_by(Holding.created_at.desc())

        # Same opt-in pagination as /transactions — omitting ?page= keeps
        # every existing caller (which expects a plain array) working
        # unchanged.
        page_param = request.args.get("page")
        if page_param:
            page = max(1, int(page_param))
            per_page = min(200, max(1, int(request.args.get("per_page", 50))))
            total = query.count()
            holdings = query.offset((page - 1) * per_page).limit(per_page).all()
        else:
            total = None
            holdings = query.all()

        results = list_holdings_with_metrics(holdings, display_currency=display_currency)
        if request.args.get("summary") == "true":
            results = [to_summary(r) for r in results]

        if total is None:
            return jsonify(results)
        return jsonify({
            "items": results,
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": (total + per_page - 1) // per_page if per_page else 0,
        })

    @app.route("/holdings/<int:holding_id>", methods=["GET"])
    @require_auth
    def get_holding(holding_id):
        holding = get_authorized_holding(holding_id)
        display_currency = request.args.get("currency", "USD").upper()
        [metrics] = list_holdings_with_metrics([holding], display_currency=display_currency)
        return jsonify(metrics)

    @app.route("/holdings/<int:holding_id>", methods=["PUT"])
    @require_auth
    def update_holding(holding_id):
        holding = get_authorized_holding(holding_id, require_write=True)
        data = request.get_json(force=True)

        if "household_id" in data:
            validate_household_reassignment(holding.user_id, data["household_id"])
            holding.household_id = data["household_id"]
        for field in ("asset_type", "symbol", "name", "country", "account", "institution", "currency", "notes", "tags", "status"):
            if field in data:
                setattr(holding, field, data[field])
        if "interest_rate" in data:
            holding.interest_rate = data["interest_rate"]
        if "maturity_date" in data:
            holding.maturity_date = date.fromisoformat(data["maturity_date"]) if data["maturity_date"] else None
        if "is_private" in data:
            holding.is_private = bool(data["is_private"])
        if "sip_amount" in data:
            holding.sip_amount = data["sip_amount"]
        if "sip_frequency" in data:
            if data["sip_frequency"] and data["sip_frequency"] not in ("weekly", "monthly", "quarterly"):
                return jsonify({"error": "sip_frequency must be weekly, monthly, or quarterly"}), 400
            holding.sip_frequency = data["sip_frequency"]
        if "sip_start_date" in data:
            holding.sip_start_date = date.fromisoformat(data["sip_start_date"]) if data["sip_start_date"] else None

        db.session.commit()
        [metrics] = list_holdings_with_metrics([holding])
        return jsonify(metrics)

    @app.route("/holdings/<int:holding_id>", methods=["DELETE"])
    @require_auth
    def delete_holding(holding_id):
        holding = get_authorized_holding(holding_id, require_write=True)
        now = datetime.utcnow()
        holding.deleted_at = now
        # Soft-delete live transactions so they disappear from position calcs.
        HoldingTransaction.query.filter_by(holding_id=holding.id).filter(
            HoldingTransaction.deleted_at.is_(None)
        ).update({"deleted_at": now}, synchronize_session=False)
        db.session.flush()
        # If that was the last holding in its account, the account itself goes too.
        forget_account_if_unused(holding.user_id, holding.account, holding.household_id)
        db.session.commit()
        return jsonify({"message": "Holding deleted"}), 200


    @app.route("/holdings/deleted", methods=["GET"])
    @require_auth
    def list_deleted_holdings():
        """Holdings the caller deleted in the last 30 days, so a mistake can be undone."""
        cutoff = datetime.utcnow() - timedelta(days=DELETED_HOLDING_DAYS)
        rows = (
            Holding.query.filter(
                Holding.user_id == g.user_id, Holding.deleted_at.isnot(None), Holding.deleted_at >= cutoff
            )
            .order_by(Holding.deleted_at.desc())
            .all()
        )
        return jsonify([
            {
                "id": h.id, "name": h.name, "symbol": h.symbol, "asset_type": h.asset_type,
                "account": h.account, "currency": h.currency, "deleted_at": h.deleted_at.isoformat(),
            }
            for h in rows
        ])

    @app.route("/holdings/<int:holding_id>/restore", methods=["POST"])
    @require_auth
    def restore_holding(holding_id):
        holding = Holding.query.get_or_404(holding_id)
        if str(holding.user_id) != str(g.user_id):
            abort(403)
        if holding.deleted_at is None:
            return jsonify({"error": "This holding is not deleted"}), 400
        if _deleted_too_long_ago(holding.deleted_at):
            return jsonify({"error": "It was deleted more than 30 days ago and cannot be restored"}), 400
        # Bring back only the transactions that went with it. Ones deleted on their own earlier
        # have a different timestamp and stay deleted.
        HoldingTransaction.query.filter_by(holding_id=holding.id, deleted_at=holding.deleted_at).update(
            {"deleted_at": None}, synchronize_session=False
        )
        holding.deleted_at = None
        db.session.commit()
        return jsonify(holding.to_dict()), 200

    @app.route("/holdings/<int:holding_id>/permanent", methods=["DELETE"])
    @require_auth
    def delete_holding_forever(holding_id):
        """Removes a holding that is already in "Recently deleted" for good, with its purchases and history."""
        holding = Holding.query.get_or_404(holding_id)
        if str(holding.user_id) != str(g.user_id):
            abort(403)
        if holding.deleted_at is None:
            return jsonify({"error": "Delete it first, then it can be removed for good"}), 400
        db.session.delete(holding)
        db.session.commit()
        return jsonify({"message": "Deleted for good"}), 200

    @app.route("/holdings/<int:holding_id>/sip-projection", methods=["GET"])
    @require_auth
    def sip_projection(holding_id):
        holding = get_authorized_holding(holding_id)
        if not holding.sip_amount or not holding.sip_frequency or not holding.sip_start_date:
            return jsonify({"error": "This holding isn't set up as a SIP yet"}), 400

        years = safe_float(request.args.get("years", 10))
        [metrics] = list_holdings_with_metrics([holding])

        upcoming = next_sip_occurrences(holding.sip_start_date, holding.sip_frequency, count=3)
        projection = project_sip_future_value(
            current_value=metrics.get("current_value", 0.0),
            sip_amount=holding.sip_amount,
            frequency=holding.sip_frequency,
            annual_rate=metrics.get("xirr"),
            years=years,
        )
        return jsonify({"upcoming_dates": upcoming, "years": years, **projection})

    # ---------------- ACCOUNTS (a registry of Holding.account names) ----------------


    # ---------------- TRANSACTIONS (buy/sell ledger) ----------------

    @app.route("/holdings/<int:holding_id>/transactions", methods=["GET"])
    @require_auth
    def list_holding_transactions(holding_id):
        get_authorized_holding(holding_id)
        txs = (
            HoldingTransaction.query.filter_by(holding_id=holding_id)
            .filter(HoldingTransaction.deleted_at.is_(None))
            .order_by(HoldingTransaction.transaction_date.desc())
            .all()
        )
        return jsonify([t.to_dict() for t in txs])

    @app.route("/holdings/<int:holding_id>/statement-events", methods=["GET"])
    @require_auth
    def holding_statement_events(holding_id):
        """What happened to a cash or bank account, so its balance history can read like a bank
        statement: expenses and income that used it, and transfers in and out."""
        get_authorized_holding(holding_id)
        events = []
        entries = (
            BudgetEntry.query.filter(BudgetEntry.user_id == g.user_id, BudgetEntry.funding_holding_id == holding_id)
            .order_by(BudgetEntry.entry_date.desc(), BudgetEntry.id.desc())
            .limit(2000)
            .all()
        )
        for e in entries:
            sign = 1 if e.entry_type == "income" else -1
            text = e.category if not e.description else f"{e.category}: {e.description}"
            events.append({"date": e.entry_date.isoformat(), "amount": sign * float(e.amount), "description": text})
        transfers = (
            AccountTransfer.query.filter(
                AccountTransfer.user_id == g.user_id,
                db.or_(AccountTransfer.from_holding_id == holding_id, AccountTransfer.to_holding_id == holding_id),
            )
            .order_by(AccountTransfer.transfer_date.desc(), AccountTransfer.id.desc())
            .limit(2000)
            .all()
        )
        for t in transfers:
            out = t.from_holding_id == holding_id
            events.append({
                "date": t.transfer_date.isoformat(),
                "amount": -float(t.amount) if out else float(t.amount),
                "description": f"Transfer to {t.to_name}" if out else f"Transfer from {t.from_name}",
            })
        # Payments on a card or loan made from this account.
        card_names_by_id = {lb.id: lb.name for lb in Liability.query.filter_by(user_id=g.user_id).all()}
        for pay in (
            LiabilityPayment.query.filter(
                LiabilityPayment.user_id == g.user_id, LiabilityPayment.paid_from_name == get_authorized_holding(holding_id).name
            )
            .order_by(LiabilityPayment.payment_date.desc(), LiabilityPayment.id.desc())
            .limit(2000)
            .all()
        ):
            events.append({
                "date": pay.payment_date.isoformat(),
                "amount": -float(pay.amount),
                "description": f"Payment to {card_names_by_id.get(pay.liability_id, 'a card')}",
            })
        # Buys have no link to the account that paid for them, so they are offered as candidates in
        # the account's own currency; the page only uses one when its cost equals a balance change.
        holding = get_authorized_holding(holding_id)
        if holding.asset_type == "cash":
            buys = (
                HoldingTransaction.query.filter(
                    HoldingTransaction.user_id == g.user_id,
                    HoldingTransaction.transaction_type == "buy",
                    HoldingTransaction.deleted_at.is_(None),
                    HoldingTransaction.currency == holding.currency,
                )
                .order_by(HoldingTransaction.transaction_date.desc(), HoldingTransaction.id.desc())
                .limit(3000)
                .all()
            )
            names = {h.id: (h.symbol or h.name) for h in Holding.query.filter(Holding.id.in_({b.holding_id for b in buys} or {-1})).all()}
            for b in buys:
                events.append({
                    "date": b.transaction_date.isoformat(),
                    "amount": -(float(b.quantity) * float(b.price_per_unit) + float(b.fees or 0)),
                    "description": f"Bought {float(b.quantity):g} {names.get(b.holding_id, '')}".strip(),
                })
        return jsonify(events)

    @app.route("/holdings/<int:holding_id>/transactions", methods=["POST"])
    @require_auth
    def create_holding_transaction(holding_id):
        holding = get_authorized_holding(holding_id, require_write=True)
        data = request.get_json(force=True)
        if data.get("transaction_type") not in TRANSACTION_TYPES:
            return jsonify({"error": f"transaction_type must be one of {list(TRANSACTION_TYPES)}"}), 400
        missing = [f for f in ("transaction_date", "quantity", "price_per_unit") if data.get(f) in (None, "")]
        if missing:
            return jsonify({"error": f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} required"}), 400
        tx = HoldingTransaction(
            holding_id=holding_id,
            user_id=g.user_id,
            transaction_type=data["transaction_type"],
            transaction_date=date.fromisoformat(data["transaction_date"]),
            quantity=safe_float(data["quantity"]),
            price_per_unit=safe_float(data["price_per_unit"]),
            currency=data.get("currency", holding.currency),
            fees=safe_float(data.get("fees", 0)),
            notes=data.get("notes"),
        )
        if tx.transaction_type == "sell":
            existing = HoldingTransaction.query.filter(
                HoldingTransaction.holding_id == holding_id, HoldingTransaction.deleted_at.is_(None)
            ).all()
            if sells_more_than_held(existing + [tx]):
                return jsonify({"error": "You are selling more than you hold on that date. Check the quantity and the date."}), 400
        db.session.add(tx)

        funding_valuation = None
        funding_source_id = data.get("funding_source_holding_id")
        if funding_source_id and tx.transaction_type == "buy":
            source_holding = get_authorized_holding(funding_source_id, require_write=True)
            source_valuations = HoldingValuation.query.filter_by(holding_id=source_holding.id).all()
            total_cost = tx.quantity * tx.price_per_unit + tx.fees
            try:
                funding_valuation = build_funding_valuation(
                    source_holding, source_valuations, total_cost, tx.currency, tx.transaction_date, g.user_id, require_funds=True,
                    apply_to_current=True, notes=f"Bought {tx.quantity:g} {holding.symbol or holding.name}",
                )
            except ValueError as e:
                db.session.rollback()
                return jsonify({"error": str(e)}), 400
            db.session.add(funding_valuation)

        db.session.commit()
        return jsonify({**tx.to_dict(), "funding_source": funding_valuation.to_dict() if funding_valuation else None}), 201

    @app.route("/transactions/<int:transaction_id>", methods=["PUT"])
    @require_auth
    def update_transaction(transaction_id):
        tx = get_authorized_transaction(transaction_id, require_write=True)
        data = request.get_json(force=True)
        if "transaction_type" in data:
            if data["transaction_type"] not in TRANSACTION_TYPES:
                return jsonify({"error": f"transaction_type must be one of {list(TRANSACTION_TYPES)}"}), 400
            tx.transaction_type = data["transaction_type"]
        if "transaction_date" in data:
            tx.transaction_date = date.fromisoformat(data["transaction_date"])
        if "quantity" in data:
            tx.quantity = safe_float(data["quantity"])
        if "price_per_unit" in data:
            tx.price_per_unit = safe_float(data["price_per_unit"])
        if "fees" in data:
            tx.fees = safe_float(data["fees"])
        if "notes" in data:
            tx.notes = data["notes"]
        if "tags" in data:
            tx.tags = data["tags"]
        if tx.transaction_type == "sell":
            ledger = HoldingTransaction.query.filter(
                HoldingTransaction.holding_id == tx.holding_id, HoldingTransaction.deleted_at.is_(None)
            ).all()
            if sells_more_than_held(ledger):
                db.session.rollback()
                return jsonify({"error": "You are selling more than you hold on that date. Check the quantity and the date."}), 400
        db.session.commit()
        return jsonify(tx.to_dict())

    @app.route("/transactions/<int:transaction_id>", methods=["DELETE"])
    @require_auth
    def delete_transaction(transaction_id):
        tx = get_authorized_transaction(transaction_id, require_write=True)
        refund = None
        # The purchase does not remember which account paid for it, so the person picks one
        # and the full cost (shares times price, plus fees) goes back into it.
        refund_id = request.args.get("refund_holding_id")
        if refund_id and tx.transaction_type == "buy":
            try:
                source = get_authorized_holding(int(refund_id), require_write=True)
            except ValueError:
                return jsonify({"error": "refund_holding_id must be a number"}), 400
            if source.asset_type != "cash":
                return jsonify({"error": "The money can only be put back into a cash or bank account"}), 400
            holding = Holding.query.get(tx.holding_id)
            try:
                refund = build_deposit_valuation(
                    source,
                    HoldingValuation.query.filter_by(holding_id=source.id).all(),
                    tx.quantity * tx.price_per_unit + (tx.fees or 0),
                    tx.currency,
                    tx.transaction_date,
                    g.user_id,
                    notes=f"Put back after deleting the purchase of {holding.symbol or holding.name}",
                    apply_to_current=True,
                )
            except ValueError as e:
                db.session.rollback()
                return jsonify({"error": str(e)}), 400
            db.session.add(refund)
        tx.deleted_at = datetime.utcnow()
        db.session.commit()
        return jsonify({"message": "Transaction deleted", "refund": refund.to_dict() if refund else None}), 200

    @app.route("/transactions/<int:transaction_id>/restore", methods=["POST"])
    @require_auth
    def restore_transaction(transaction_id):
        """Undo for a deleted purchase or sale. Only works for a transaction deleted on its own
        (not as part of deleting a holding) in the last 30 days."""
        tx = HoldingTransaction.query.get_or_404(transaction_id)
        get_authorized_holding(tx.holding_id, require_write=True)
        if tx.deleted_at is None:
            return jsonify({"error": "This transaction is not deleted"}), 400
        if _deleted_too_long_ago(tx.deleted_at):
            return jsonify({"error": "It was deleted more than 30 days ago and cannot be restored"}), 400
        holding = Holding.query.get(tx.holding_id)
        if holding.deleted_at is not None:
            return jsonify({"error": "Restore the holding first"}), 400
        tx.deleted_at = None
        ledger = HoldingTransaction.query.filter(
            HoldingTransaction.holding_id == tx.holding_id, HoldingTransaction.deleted_at.is_(None)
        ).all()
        if sells_more_than_held(ledger):
            db.session.rollback()
            return jsonify({"error": "Restoring this would leave you selling more than you hold. Restore the earlier purchase first."}), 400
        db.session.commit()
        return jsonify(tx.to_dict()), 200

    @app.route("/transactions", methods=["GET"])
    @require_auth
    def list_all_transactions():
        """Global transaction log, filterable by asset type / account / date range / country."""
        household_id_param = request.args.get("household_id")
        holdings = scoped_holdings_query(household_id_param).all()
        holdings_by_id = {h.id: h for h in holdings}

        asset_type = request.args.get("asset_type")
        # "income", "expense" and "transfer" pick the cash-flow entries instead of a kind of holding.
        flow_kind = asset_type if asset_type in ("income", "expense", "transfer", "card") else None
        if flow_kind:
            asset_type = None
        country = request.args.get("country")
        account = (request.args.get("account") or "").strip().lower()
        search = (request.args.get("search") or "").strip().lower()
        # Pagination is opt-in via ?page=. A page only needs the newest page*per_page rows of each
        # source (trades, balance updates, income/expenses, transfers), so that is all that is loaded.
        page_param = request.args.get("page")
        page = max(1, int(page_param)) if page_param else 1
        per_page = min(200, max(1, int(request.args.get("per_page", 50))))
        window = page * per_page
        entry_total = 0
        transfer_total = 0
        matching_ids = [
            h.id for h in holdings
            if not flow_kind
            and (not asset_type or h.asset_type == asset_type)
            and (not country or h.country == country)
            and (not account or ((h.account or "").strip() or h.name.strip()).lower() == account)
            and (not search or search in (h.symbol or "").lower() or search in h.name.lower())
        ]

        query = HoldingTransaction.query.filter(
            HoldingTransaction.holding_id.in_(matching_ids),
            HoldingTransaction.deleted_at.is_(None),
        )

        date_from = request.args.get("date_from")
        if date_from:
            query = query.filter(HoldingTransaction.transaction_date >= date.fromisoformat(date_from))
        date_to = request.args.get("date_to")
        if date_to:
            query = query.filter(HoldingTransaction.transaction_date <= date.fromisoformat(date_to))

        query = query.order_by(HoldingTransaction.transaction_date.desc(), HoldingTransaction.id.desc())

        # Cash, bank, real estate and the like have no buys or sells: their history is the balance
        # they were set to. Those updates are listed too, so choosing All Types or All Accounts
        # really shows everything. They are read only here (edit them on the holding's own page).
        balance_holding_ids = [h.id for h in holdings if h.id in matching_ids and h.asset_type not in QUANTITY_BASED_TYPES]
        balance_rows = []
        if balance_holding_ids:
            val_query = HoldingValuation.query.filter(HoldingValuation.holding_id.in_(balance_holding_ids))
            if date_from:
                val_query = val_query.filter(HoldingValuation.valuation_date >= date.fromisoformat(date_from))
            if date_to:
                val_query = val_query.filter(HoldingValuation.valuation_date <= date.fromisoformat(date_to))
            balance_rows = val_query.all()

        # Income, expenses and transfers between accounts. They carry no account of their own in
        # the filter, so they are left out when a specific account or country is chosen.
        flow_rows = []
        account_holding_ids = [
            h.id for h in holdings if account and ((h.account or "").strip() or h.name.strip()).lower() == account
        ]
        if not country and (not asset_type or flow_kind):
            entry_q = BudgetEntry.query.filter(BudgetEntry.user_id == g.user_id)
            if household_id_param:
                entry_q = BudgetEntry.query.filter(
                    BudgetEntry.household_id == household_id_param, BudgetEntry.is_private == False  # noqa: E712
                )
            if account:
                # Choosing an account lists what was paid from it or deposited into it.
                ids = account_holding_ids or [-1]
                entry_q = entry_q.filter(db.or_(
                    BudgetEntry.funding_holding_id.in_(ids), BudgetEntry.deposit_target_holding_id.in_(ids)
                ))
            if flow_kind in ("income", "expense"):
                entry_q = entry_q.filter(BudgetEntry.entry_type == flow_kind)
            if flow_kind == "card":
                # Spending put on a credit card, and the payments made to one.
                entry_q = entry_q.filter(db.or_(
                    BudgetEntry.charged_liability_id.isnot(None), BudgetEntry.linked_liability_id.isnot(None)
                ))
            if date_from:
                entry_q = entry_q.filter(BudgetEntry.entry_date >= date.fromisoformat(date_from))
            if date_to:
                entry_q = entry_q.filter(BudgetEntry.entry_date <= date.fromisoformat(date_to))
            if search:
                entry_q = entry_q.filter(db.or_(
                    db.func.lower(BudgetEntry.category).contains(search),
                    db.func.lower(db.func.coalesce(BudgetEntry.description, "")).contains(search),
                ))
            if flow_kind != "transfer":
                card_names = {lb.id: lb.name for lb in Liability.query.filter_by(user_id=g.user_id).all()}
                _paid_from_holdings = {h.id: h.name for h in holdings}
                entry_q = entry_q.order_by(BudgetEntry.entry_date.desc(), BudgetEntry.id.desc())
                if page_param:
                    entry_total = entry_q.count()
                    entry_rows = entry_q.limit(window).all()
                else:
                    entry_rows = entry_q.limit(5000).all()
                for e in entry_rows:
                    flow_rows.append({
                        "id": f"entry-{e.id}", "holding_id": None, "transaction_type": e.entry_type,
                        "transaction_date": e.entry_date.isoformat(), "quantity": 1, "price_per_unit": e.amount,
                        "currency": e.currency, "fees": 0, "notes": e.description, "tags": [],
                        "paid_from": (
                            _paid_from_holdings.get(e.funding_holding_id or e.deposit_target_holding_id)
                            if (e.funding_holding_id or e.deposit_target_holding_id)
                            else card_names.get(e.charged_liability_id) if e.charged_liability_id else None
                        ),
                        "created_at": e.created_at.isoformat() if getattr(e, "created_at", None) else None,
                        "holding_name": (
                            f"{e.category} ({card_names[e.charged_liability_id or e.linked_liability_id]})"
                            if (e.charged_liability_id or e.linked_liability_id) in card_names else e.category
                        ),
                        "holding_symbol": None,
                        "asset_type": "cash_flow", "country": None,
                    })
            if not flow_kind or flow_kind == "transfer":
                tr_q = AccountTransfer.query.filter(AccountTransfer.user_id == g.user_id)
                if account:
                    tr_q = tr_q.filter(db.or_(
                        db.func.lower(AccountTransfer.from_name) == account, db.func.lower(AccountTransfer.to_name) == account
                    ))
                if date_from:
                    tr_q = tr_q.filter(AccountTransfer.transfer_date >= date.fromisoformat(date_from))
                if date_to:
                    tr_q = tr_q.filter(AccountTransfer.transfer_date <= date.fromisoformat(date_to))
                tr_q = tr_q.order_by(AccountTransfer.transfer_date.desc(), AccountTransfer.id.desc())
                for tr in tr_q.limit(2000).all():
                    label = f"{tr.from_name} to {tr.to_name}"
                    if search and search not in label.lower():
                        continue
                    transfer_total += 1
                    flow_rows.append({
                        "id": f"transfer-{tr.id}", "holding_id": None, "transaction_type": "transfer",
                        "transaction_date": tr.transfer_date.isoformat(), "quantity": 1, "price_per_unit": tr.amount,
                        "currency": tr.currency, "fees": 0, "notes": tr.note,
                        "tags": [], "created_at": tr.created_at.isoformat() if tr.created_at else None,
                        "holding_name": label, "holding_symbol": None, "asset_type": "cash_flow", "country": None,
                    })
            if not flow_kind or flow_kind in ("transfer", "card"):
                # Payments made on a card or loan from the Liabilities page.
                card_by_id = {lb.id: lb.name for lb in Liability.query.filter_by(user_id=g.user_id).all()}
                account_names = {h.name.strip().lower() for h in holdings if h.id in account_holding_ids}
                pay_q = LiabilityPayment.query.filter(LiabilityPayment.user_id == g.user_id)
                if date_from:
                    pay_q = pay_q.filter(LiabilityPayment.payment_date >= date.fromisoformat(date_from))
                if date_to:
                    pay_q = pay_q.filter(LiabilityPayment.payment_date <= date.fromisoformat(date_to))
                pay_q = pay_q.order_by(LiabilityPayment.payment_date.desc(), LiabilityPayment.id.desc())
                for p in pay_q.limit(2000).all():
                    card_name = card_by_id.get(p.liability_id, "a card")
                    label = f"Payment to {card_name}"
                    if account and (p.paid_from_name or "").strip().lower() not in account_names and card_name.strip().lower() != account:
                        continue
                    if search and search not in label.lower():
                        continue
                    transfer_total += 1
                    flow_rows.append({
                        "id": f"payment-{p.id}", "holding_id": None, "transaction_type": "transfer",
                        "transaction_date": p.payment_date.isoformat(), "quantity": 1, "price_per_unit": p.amount,
                        "currency": p.currency, "fees": 0, "notes": None, "paid_from": p.paid_from_name,
                        "tags": [], "created_at": p.created_at.isoformat() if p.created_at else None,
                        "holding_name": label, "holding_symbol": None, "asset_type": "cash_flow", "country": None,
                    })

        # What each balance entry changed: the balance minus the one before it for that account.
        balance_change = {}
        if balance_rows:
            by_holding = {}
            for v in HoldingValuation.query.filter(HoldingValuation.holding_id.in_({v.holding_id for v in balance_rows})).all():
                by_holding.setdefault(v.holding_id, []).append(v)
            for vals in by_holding.values():
                vals.sort(key=valuation_order)
                for i, v in enumerate(vals):
                    balance_change[v.id] = (v.value - vals[i - 1].value) if i else None

        def _balance_dict(v):
            holding = holdings_by_id.get(v.holding_id)
            return {
                "change": balance_change.get(v.id),
                "id": f"balance-{v.id}",
                "holding_id": v.holding_id,
                "transaction_type": "balance_update",
                "transaction_date": (v.event_date or v.valuation_date).isoformat(),
                "quantity": 1,
                "price_per_unit": v.value,
                "currency": v.currency,
                "fees": 0,
                "notes": v.notes,
                "tags": [],
                "created_at": v.created_at.isoformat() if v.created_at else None,
                "holding_name": holding.name if holding else None,
                "holding_symbol": holding.symbol if holding else None,
                "asset_type": holding.asset_type if holding else None,
                "country": holding.country if holding else None,
            }

        # Pagination is opt-in via ?page=: omitting it returns the full
        # array exactly as before (every existing caller keeps working
        # unchanged). A transaction log can grow into the thousands over
        # years of use, so a caller that does want to page through it
        # rather than fetch everything at once can with ?page=&per_page=.
        if balance_rows or flow_rows:
            trade_dicts = []
            if page_param:
                trade_total = query.count()
                trade_rows = query.limit(window).all()
            else:
                trade_rows = query.all()
            for t in trade_rows:
                holding = holdings_by_id.get(t.holding_id)
                trade_dicts.append({
                    **t.to_dict(),
                    "holding_name": holding.name if holding else None,
                    "holding_symbol": holding.symbol if holding else None,
                    "asset_type": holding.asset_type if holding else None,
                    "country": holding.country if holding else None,
                })
            merged = sorted(trade_dicts + [_balance_dict(v) for v in balance_rows] + flow_rows, key=lambda r: (r["transaction_date"], r.get("created_at") or ""), reverse=True)
            if page_param:
                total = trade_total + len(balance_rows) + entry_total + transfer_total
                results = merged[(page - 1) * per_page: page * per_page]
            else:
                total = None
                results = merged
        else:
            if page_param:
                total = query.count()
                txs = query.offset((page - 1) * per_page).limit(per_page).all()
            else:
                total = None
                txs = query.all()

            results = []
            for t in txs:
                holding = holdings_by_id.get(t.holding_id)
                results.append({
                    **t.to_dict(),
                    "holding_name": holding.name if holding else None,
                    "holding_symbol": holding.symbol if holding else None,
                    "asset_type": holding.asset_type if holding else None,
                    "country": holding.country if holding else None,
                })

        if total is None:
            return jsonify(results)
        return jsonify({
            "items": results,
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": (total + per_page - 1) // per_page if per_page else 0,
        })

    # ---------------- VALUATIONS (non-tradeable holdings) ----------------

    @app.route("/holdings/<int:holding_id>/valuations", methods=["GET"])
    @require_auth
    def list_holding_valuations(holding_id):
        get_authorized_holding(holding_id)
        vals = (
            HoldingValuation.query.filter_by(holding_id=holding_id)
            .order_by(HoldingValuation.valuation_date.desc(), HoldingValuation.id.desc())
            .all()
        )
        return jsonify([v.to_dict() for v in vals])

    @app.route("/holdings/<int:holding_id>/valuations", methods=["POST"])
    @require_auth
    def create_holding_valuation(holding_id):
        holding = get_authorized_holding(holding_id, require_write=True)
        data = request.get_json(force=True)
        missing = [f for f in ("valuation_date", "value") if data.get(f) in (None, "")]
        if missing:
            return jsonify({"error": f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} required"}), 400
        val = HoldingValuation(
            holding_id=holding_id,
            user_id=g.user_id,
            valuation_date=date.fromisoformat(data["valuation_date"]),
            value=safe_float(data["value"]),
            currency=data.get("currency", holding.currency),
            notes=data.get("notes"),
        )
        db.session.add(val)
        db.session.commit()
        return jsonify(val.to_dict()), 201

    @app.route("/valuations/<int:valuation_id>", methods=["PUT"])
    @require_auth
    def update_valuation(valuation_id):
        """Fixes a wrong date or value on an existing history row."""
        val = HoldingValuation.query.get_or_404(valuation_id)
        holding = get_authorized_holding(val.holding_id, require_write=True)
        data = request.get_json(force=True)
        # For a bank account, the lines after this one keep their own changes, so they are
        # picked out now, before a new date can move this line in the order.
        later_lines = []
        if holding.asset_type == "cash":
            ordered = sorted(HoldingValuation.query.filter_by(holding_id=holding.id).all(), key=valuation_order)
            position = next(i for i, v in enumerate(ordered) if v.id == val.id)
            later_lines = ordered[position + 1 :]
        old_value = val.value
        if "valuation_date" in data:
            try:
                val.valuation_date = date.fromisoformat(data["valuation_date"])
            except (TypeError, ValueError):
                return jsonify({"error": "valuation_date must be YYYY-MM-DD"}), 400
        if "value" in data:
            if data["value"] in (None, ""):
                return jsonify({"error": "value is required"}), 400
            try:
                new_value = float(data["value"])
            except (TypeError, ValueError):
                return jsonify({"error": "value must be a number"}), 400
            if new_value != new_value or new_value in (float("inf"), float("-inf")):
                return jsonify({"error": "value must be a number"}), 400
            val.value = new_value
            for later in later_lines:
                later.value = round(later.value + (new_value - old_value), 6)
        if "notes" in data:
            val.notes = data["notes"]
        db.session.commit()
        return jsonify(val.to_dict())

    @app.route("/valuations/<int:valuation_id>", methods=["DELETE"])
    @require_auth
    def delete_valuation(valuation_id):
        val = HoldingValuation.query.get_or_404(valuation_id)
        holding = get_authorized_holding(val.holding_id, require_write=True)
        if holding.asset_type == "cash":
            # A bank line records a change in the balance. Taking the line away takes its change
            # out of every balance after it, so the money does not land on some other line.
            ordered = sorted(HoldingValuation.query.filter_by(holding_id=holding.id).all(), key=valuation_order)
            position = next(i for i, v in enumerate(ordered) if v.id == val.id)
            if position > 0:
                change = val.value - ordered[position - 1].value
                for later in ordered[position + 1 :]:
                    later.value = round(later.value - change, 6)
        db.session.delete(val)
        db.session.commit()
        return jsonify({"message": "Valuation deleted"}), 200

    # ---------------- PRICE HISTORY / LOOKUP ----------------

    @app.route("/holdings/<int:holding_id>/price-history", methods=["GET"])
    @require_auth
    def get_holding_price_history(holding_id):
        holding = get_authorized_holding(holding_id)
        if holding.asset_type not in ("stock", "mutual_fund", "crypto", "commodity") or not holding.symbol:
            return jsonify([])
        rows = (
            PriceHistory.query.filter_by(asset_type=holding.asset_type, symbol=holding.symbol)
            .order_by(PriceHistory.price_date.asc())
            .all()
        )
        return jsonify([r.to_dict() for r in rows])

    @app.route("/price-lookup", methods=["GET"])
    @require_auth
    def price_lookup():
        """Used by the Add Transaction form's 'fetch historical price' button."""
        asset_type = request.args.get("asset_type", "")
        symbol = request.args.get("symbol", "")
        target_date = request.args.get("date")
        currency = request.args.get("currency", "USD")
        if not asset_type or not symbol:
            return jsonify({"error": "asset_type and symbol are required"}), 400

        if target_date:
            price = price_service.get_historical_price(asset_type, symbol, date.fromisoformat(target_date), currency)
        else:
            price = price_service.get_current_price(asset_type, symbol, currency)

        return jsonify({"price": price})

    # ---------------- DASHBOARD ----------------

    @app.route("/dashboard", methods=["GET"])
    @require_auth
    def get_dashboard():
        household_id_param = request.args.get("household_id")
        display_currency = request.args.get("currency", "USD").upper()
        holdings = scoped_holdings_query(household_id_param).all()
        holdings_by_id = {h.id: h for h in holdings}
        holdings_with_metrics = list_holdings_with_metrics(holdings, display_currency=display_currency)
        all_transactions = HoldingTransaction.query.filter(
            HoldingTransaction.holding_id.in_([h.id for h in holdings]),
            HoldingTransaction.deleted_at.is_(None),
        ).all()
        liabilities = scoped_liabilities_query(household_id_param).all()
        total_liabilities = total_liabilities_display(liabilities, display_currency=display_currency)
        return jsonify(build_dashboard(
            holdings_with_metrics, holdings_by_id, display_currency=display_currency,
            all_transactions=all_transactions, total_liabilities=total_liabilities,
        ))

    # ---------------- EXCHANGE RATES ----------------

    @app.route("/exchange-rates", methods=["GET"])
    @require_auth
    def get_exchange_rates():
        base = request.args.get("base", "USD").upper()
        targets = ["USD", "INR", "AUD", "GBP", "EUR", "CAD"]
        rates = {t: (1.0 if t == base else price_service.get_rate(base, t)) for t in targets}
        return jsonify({"base": base, "rates": rates})

    @app.route("/price-cache-status", methods=["GET"])
    @require_auth
    def price_cache_status():
        return jsonify(price_service.get_cache_status())

    # ---------------- BENCHMARK COMPARISON ----------------

    @app.route("/benchmark", methods=["GET"])
    @require_auth
    def get_benchmark():
        symbol = request.args.get("symbol", "SPY")
        household_id_param = request.args.get("household_id")
        if household_id_param and household_id_param not in get_member_household_ids(g.user_id):
            abort(403)
        result = get_benchmark_comparison(
            g.user_id if not household_id_param else None, symbol, household_id_param
        )
        if result is None:
            return jsonify({"error": "Not enough transaction/price data to compute a comparison"}), 404
        return jsonify(result)

    # ---------------- TAX SUMMARY ----------------

    @app.route("/tax-summary", methods=["GET"])
    @require_auth
    def tax_summary():
        household_id_param = request.args.get("household_id")
        if household_id_param and household_id_param not in get_member_household_ids(g.user_id):
            abort(403)
        cost_basis_method = request.args.get("cost_basis_method", "average")
        if cost_basis_method not in COST_BASIS_METHODS:
            return jsonify({"error": f"cost_basis_method must be one of {COST_BASIS_METHODS}"}), 400
        result = get_tax_summary(
            g.user_id if not household_id_param else None, household_id_param, cost_basis_method=cost_basis_method
        )
        return jsonify({"rows": result, "disclaimer": TAX_DISCLAIMER, "cost_basis_method": cost_basis_method})

    # ---------------- INCOME (dividends and interest) ----------------

    @app.route("/income-summary", methods=["GET"])
    @require_auth
    def income_summary():
        household_id_param = request.args.get("household_id")
        if household_id_param and household_id_param not in get_member_household_ids(g.user_id):
            abort(403)
        display_currency = request.args.get("currency", "USD").upper()
        return jsonify(
            get_income_summary(
                g.user_id if not household_id_param else None, household_id_param, display_currency=display_currency
            )
        )

    # ---------------- PRICE ALERTS ----------------


    # ---------------- CSV IMPORT ----------------
    # The broker-specific importer (Zerodha/Groww/Fidelity/Robinhood) was
    # removed in favor of one simple deterministic format below -- no
    # broker picker, and no AI call for the common case.


    # ---------------- NET WORTH HISTORY (real daily snapshots) ----------------


    # ---------------- HOUSEHOLDS ----------------


    # ---------------- INTERNAL: DAILY SNAPSHOT / WEEKLY DIGEST TRIGGERS ----------------


    # ---------------- SEARCH SYMBOLS (AUTOCOMPLETE) ----------------


    # ---------------- AI FEATURES (owner/editor only, graceful when unconfigured) ----------------


    # ---------------- GOALS ----------------


    # ---------------- LIABILITIES ----------------


    # ---------------- MILESTONES (auto-detected, from the daily snapshot job) ----------------


    # ---------------- ACCOUNT DATA (Settings page: export / danger zone) ----------------


    # ---------------- BUDGET (income / expenses — independent of net worth) ----------------


    h = SimpleNamespace(
        get_authorized_holding=get_authorized_holding,
        get_authorized_liability=get_authorized_liability,
        get_authorized_transaction=get_authorized_transaction,
        require_ai_access=require_ai_access,
        scoped_holdings_query=scoped_holdings_query,
        scoped_liabilities_query=scoped_liabilities_query,
        validate_household_id_for_write=validate_household_id_for_write,
        validate_household_reassignment=validate_household_reassignment,
    )
    register_all(app, h)

    from .price_refresher import start_if_enabled as _start_price_refresher

    _start_price_refresher(app)

    return app


if __name__ == "__main__":
    app = create_app()
    app.run(debug=True, port=5001)
