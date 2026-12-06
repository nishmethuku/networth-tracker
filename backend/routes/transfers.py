"""Routes: transfers of money between two of a person's cash accounts."""
from datetime import date

from flask import g, jsonify, request

from ..auth import require_auth
from ..holdings_service import build_deposit_valuation, build_funding_valuation, repair_balance_history
from ..models import (
    AccountTransfer,
    BudgetEntry,
    Holding,
    HoldingTransaction,
    HoldingValuation,
    LiabilityPayment,
    db,
)
from ..services import safe_float


def register(app, h):
    get_authorized_holding = h.get_authorized_holding

    def _cash(holding_id, label):
        holding = get_authorized_holding(holding_id, require_write=True)
        if holding.asset_type != "cash":
            raise ValueError(f"The {label} account must be a cash account")
        return holding

    @app.route("/holdings/<int:holding_id>/repair-history", methods=["POST"])
    @require_auth
    def repair_holding_history(holding_id):
        """Re-date an account's older balance lines to their real transaction dates and redo the
        balances after them. ?dry_run=1 only reports what would change."""
        holding = get_authorized_holding(holding_id, require_write=True)
        if holding.asset_type != "cash":
            return jsonify({"error": "Only cash accounts have a balance history to repair"}), 400
        events = []
        for e in BudgetEntry.query.filter(BudgetEntry.user_id == g.user_id, BudgetEntry.funding_holding_id == holding_id).all():
            events.append((e.entry_date, (1 if e.entry_type == "income" else -1) * float(e.amount)))
        for t in AccountTransfer.query.filter(
            AccountTransfer.user_id == g.user_id,
            db.or_(AccountTransfer.from_holding_id == holding_id, AccountTransfer.to_holding_id == holding_id),
        ).all():
            events.append((t.transfer_date, -float(t.amount) if t.from_holding_id == holding_id else float(t.amount)))
        for b in HoldingTransaction.query.filter(
            HoldingTransaction.user_id == g.user_id, HoldingTransaction.transaction_type == "buy",
            HoldingTransaction.deleted_at.is_(None), HoldingTransaction.currency == holding.currency,
        ).all():
            events.append((b.transaction_date, -(float(b.quantity) * float(b.price_per_unit) + float(b.fees or 0))))
        for p in LiabilityPayment.query.filter(
            LiabilityPayment.user_id == g.user_id, LiabilityPayment.paid_from_name == holding.name,
        ).all():
            events.append((p.payment_date, -float(p.amount)))
        valuations = HoldingValuation.query.filter_by(holding_id=holding_id).all()
        before = max(valuations, key=lambda v: (v.valuation_date, v.id or 0)).value if valuations else None
        changes = repair_balance_history(valuations, events)
        after = max(valuations, key=lambda v: (v.valuation_date, v.id or 0)).value if valuations else None
        if request.args.get("dry_run") in ("1", "true"):
            db.session.rollback()
        else:
            db.session.commit()
        return jsonify({"holding": holding.name, "balance_before": before, "balance_after": after,
                        "changed": len(changes), "changes": changes})

    @app.route("/transfers", methods=["GET"])
    @require_auth
    def list_transfers():
        rows = AccountTransfer.query.filter_by(user_id=g.user_id).order_by(
            AccountTransfer.transfer_date.desc(), AccountTransfer.id.desc()
        ).limit(200).all()
        return jsonify([r.to_dict() for r in rows])

    @app.route("/transfers", methods=["POST"])
    @require_auth
    def create_transfer():
        data = request.get_json(force=True)
        amount = safe_float(data.get("amount"))
        if not amount or amount <= 0:
            return jsonify({"error": "amount must be greater than 0"}), 400
        try:
            paid_on = date.fromisoformat(data["transfer_date"]) if data.get("transfer_date") else date.today()
        except ValueError:
            return jsonify({"error": "transfer_date must be YYYY-MM-DD"}), 400
        if paid_on > date.today():
            return jsonify({"error": "transfer_date can't be in the future"}), 400
        if not data.get("from_holding_id") or not data.get("to_holding_id"):
            return jsonify({"error": "Pick the account the money leaves and the account it goes into"}), 400
        if str(data["from_holding_id"]) == str(data["to_holding_id"]):
            return jsonify({"error": "Pick two different accounts"}), 400
        note = (data.get("note") or "").strip()[:200] or None

        try:
            source = _cash(data["from_holding_id"], "source")
            target = _cash(data["to_holding_id"], "destination")
            currency = data.get("currency") or source.currency
            out = build_funding_valuation(
                source,
                HoldingValuation.query.filter_by(holding_id=source.id).all(),
                amount,
                currency,
                paid_on,
                g.user_id,
                notes=f"Transfer to {target.name}",
                require_funds=True,
                apply_to_current=True,
            )
            into = build_deposit_valuation(
                target,
                HoldingValuation.query.filter_by(holding_id=target.id).all(),
                amount,
                currency,
                paid_on,
                g.user_id,
                notes=f"Transfer from {source.name}",
                apply_to_current=True,
            )
        except ValueError as e:
            db.session.rollback()
            return jsonify({"error": str(e)}), 400

        db.session.add(out)
        db.session.add(into)
        record = AccountTransfer(
            user_id=g.user_id,
            from_holding_id=source.id,
            to_holding_id=target.id,
            from_name=source.name,
            to_name=target.name,
            amount=amount,
            currency=currency,
            transfer_date=paid_on,
            note=note,
        )
        db.session.add(record)
        db.session.commit()
        return jsonify({"transfer": record.to_dict(), "from_balance": out.to_dict(), "to_balance": into.to_dict()}), 201

    @app.route("/transfers/<int:transfer_id>", methods=["DELETE"])
    @require_auth
    def delete_transfer(transfer_id):
        """Undoes a transfer: the money goes back to the account it left, and the record is removed."""
        record = AccountTransfer.query.get_or_404(transfer_id)
        if str(record.user_id) != str(g.user_id):
            return jsonify({"error": "Forbidden"}), 403
        # An account removed by the user is only soft-deleted, so its id is still on the record.
        # With either account gone there is nothing to move back, so just clear the entry.
        def _gone(holding_id):
            if not holding_id:
                return True
            holding = Holding.query.get(holding_id)
            return holding is None or holding.deleted_at is not None

        if _gone(record.from_holding_id) or _gone(record.to_holding_id):
            db.session.delete(record)
            db.session.commit()
            return jsonify({"message": "Transfer removed. One of its accounts no longer exists, so no balance was changed"}), 200
        try:
            source = _cash(record.from_holding_id, "source")
            target = _cash(record.to_holding_id, "destination")
            back = build_deposit_valuation(
                source,
                HoldingValuation.query.filter_by(holding_id=source.id).all(),
                record.amount,
                record.currency,
                record.transfer_date,
                g.user_id,
                notes=f"Transfer to {target.name} undone",
                apply_to_current=True,
            )
            away = build_funding_valuation(
                target,
                HoldingValuation.query.filter_by(holding_id=target.id).all(),
                record.amount,
                record.currency,
                record.transfer_date,
                g.user_id,
                notes=f"Transfer from {source.name} undone",
                apply_to_current=True,
            )
        except ValueError as e:
            db.session.rollback()
            return jsonify({"error": str(e)}), 400
        db.session.add(back)
        db.session.add(away)
        db.session.delete(record)
        db.session.commit()
        return jsonify({"message": "Transfer undone"}), 200
