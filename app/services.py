"""
Service layer: implements every business rule from the assignment.

    AdvancePayoutService   -> Question 1, Rule 1 (advance payout, idempotent)
    ReconciliationService  -> Question 1, Rule 2 (final payout calculation)
    WithdrawalService      -> Question 1, Rule 3 + Question 2 (withdrawal
                               restriction + failed-payout recovery)
    BalanceService         -> read-side helper
"""

import uuid
from datetime import datetime, timedelta, timezone

from app.db import transaction
from app.repositories import LedgerRepository, PayoutRepository, SaleRepository

ADVANCE_RATE = 0.10
WITHDRAWAL_COOLDOWN = timedelta(hours=24)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# ----------------------------------------------------------------------
# Question 1 / Rule 1 — Advance Payout
# ----------------------------------------------------------------------
class AdvancePayoutService:
    """
    Runs as a scheduled job. Must be safe to run repeatedly / concurrently
    without ever double-paying a sale (assignment's explicit requirement).
    """

    def __init__(self, conn):
        self.conn = conn

    def run(self) -> dict:
        sales = SaleRepository(self.conn).list_pending_without_advance()
        paid, skipped = [], []

        for sale in sales:
            advance_amount = round(sale["earning"] * ADVANCE_RATE, 2)
            with transaction(self.conn):
                sale_repo = SaleRepository(self.conn)
                ledger_repo = LedgerRepository(self.conn)

                # Atomic conditional UPDATE is the idempotency guard:
                # if another job run already flipped this row, rowcount
                # is 0 and we skip -- no double advance is possible even
                # under concurrent execution.
                did_transfer = sale_repo.try_mark_advance_transferred(
                    sale["id"], advance_amount
                )
                if not did_transfer:
                    skipped.append(sale["id"])
                    continue

                ledger_repo.add_entry(
                    id=new_id("ldg"),
                    user_id=sale["user_id"],
                    sale_id=sale["id"],
                    payout_id=None,
                    entry_type="ADVANCE_PAYOUT",
                    amount=advance_amount,
                    description=f"10% advance on sale {sale['id']}",
                    created_at=now_iso(),
                )
                paid.append({"sale_id": sale["id"], "amount": advance_amount})

        return {"paid": paid, "skipped_already_paid": skipped}


# ----------------------------------------------------------------------
# Question 1 / Rule 2 — Final Payout Calculation (reconciliation)
# ----------------------------------------------------------------------
class ReconciliationService:
    def __init__(self, conn):
        self.conn = conn

    def set_sale_status(self, sale_id: str, status: str) -> None:
        """Admin action: pending -> approved | rejected."""
        if status not in ("approved", "rejected"):
            raise ValueError("status must be 'approved' or 'rejected'")
        with transaction(self.conn):
            ok = SaleRepository(self.conn).set_status(sale_id, status)
            if not ok:
                raise ValueError(
                    f"sale {sale_id} not found, or not in a transitionable ('pending') state"
                )

    def reconcile_all(self) -> dict:
        """
        Computes final payout adjustments for every approved/rejected
        sale that hasn't been financially reconciled yet. Idempotent
        the same way advance payout is: the reconciled flag flip is an
        atomic conditional UPDATE.
        """
        sale_repo = SaleRepository(self.conn)
        ledger_repo = LedgerRepository(self.conn)
        candidates = sale_repo.list_unreconciled_finalized()

        results = []
        for sale in candidates:
            with transaction(self.conn):
                ok = sale_repo.try_mark_reconciled(sale["id"], now_iso())
                if not ok:
                    continue  # already reconciled by another run

                if sale["status"] == "approved":
                    # Case 1: remaining payout = earning - advance already paid
                    amount = round(sale["earning"] - sale["advance_amount"], 2)
                    entry_type = "RECON_APPROVED"
                    desc = f"Approved sale {sale['id']}: earning-advance"
                else:
                    # Case 2: claw back the advance the user wasn't entitled to
                    amount = round(-sale["advance_amount"], 2)
                    entry_type = "RECON_REJECTED"
                    desc = f"Rejected sale {sale['id']}: advance clawback"

                ledger_repo.add_entry(
                    id=new_id("ldg"),
                    user_id=sale["user_id"],
                    sale_id=sale["id"],
                    payout_id=None,
                    entry_type=entry_type,
                    amount=amount,
                    description=desc,
                    created_at=now_iso(),
                )
                results.append(
                    {"sale_id": sale["id"], "status": sale["status"], "adjustment": amount}
                )
        return {"reconciled": results}


# ----------------------------------------------------------------------
# Question 1 / Rule 3 + Question 2 — Withdrawals & Failed Payout Recovery
# ----------------------------------------------------------------------
class WithdrawalService:
    def __init__(self, conn):
        self.conn = conn

    def initiate_withdrawal(self, user_id: str, amount: float) -> dict:
        if amount <= 0:
            raise ValueError("withdrawal amount must be positive")

        payout_repo = PayoutRepository(self.conn)
        ledger_repo = LedgerRepository(self.conn)

        # Rule 3: one withdrawal per 24h. Only initiated/completed
        # withdrawals count -- a failed one must not block retry (Q2).
        last = payout_repo.last_blocking_withdrawal(user_id)
        if last is not None:
            last_time = datetime.fromisoformat(last["created_at"])
            elapsed = datetime.now(timezone.utc) - last_time
            if elapsed < WITHDRAWAL_COOLDOWN:
                retry_after = WITHDRAWAL_COOLDOWN - elapsed
                raise PermissionError(
                    f"Withdrawal not allowed yet. Retry after "
                    f"{retry_after.seconds // 3600}h {(retry_after.seconds // 60) % 60}m."
                )

        balance = ledger_repo.get_balance(user_id)
        if amount > balance:
            raise ValueError(f"Insufficient balance: requested {amount}, available {balance}")

        payout_id = new_id("payout")
        with transaction(self.conn):
            payout_repo.create(payout_id, user_id, amount, now_iso())
            ledger_repo.add_entry(
                id=new_id("ldg"),
                user_id=user_id,
                sale_id=None,
                payout_id=payout_id,
                entry_type="WITHDRAWAL_DEBIT",
                amount=-amount,
                description=f"Withdrawal {payout_id} initiated",
                created_at=now_iso(),
            )
        return {"payout_id": payout_id, "amount": amount, "status": "initiated"}

    def update_payout_status(self, payout_id: str, new_status: str) -> dict:
        """
        Question 2: if a payout later becomes cancelled/rejected/failed,
        credit the amount back to the withdrawable balance so the user
        can immediately retry.
        """
        if new_status not in ("completed", "failed", "cancelled", "rejected"):
            raise ValueError("invalid payout status")

        payout_repo = PayoutRepository(self.conn)
        ledger_repo = LedgerRepository(self.conn)
        payout = payout_repo.get(payout_id)
        if payout is None:
            raise ValueError(f"payout {payout_id} not found")

        with transaction(self.conn):
            # Guard: only transitions out of 'initiated' are honored, so
            # a duplicate status callback can never double-reverse funds.
            ok = payout_repo.try_transition_status(payout_id, new_status, now_iso())
            if not ok:
                return {"payout_id": payout_id, "status": payout["status"], "note": "no-op (already finalized)"}

            if new_status in ("failed", "cancelled", "rejected"):
                ledger_repo.add_entry(
                    id=new_id("ldg"),
                    user_id=payout["user_id"],
                    sale_id=None,
                    payout_id=payout_id,
                    entry_type="WITHDRAWAL_REVERSAL",
                    amount=payout["amount"],
                    description=f"Reversal for {new_status} withdrawal {payout_id}",
                    created_at=now_iso(),
                )
        return {"payout_id": payout_id, "status": new_status}


class BalanceService:
    def __init__(self, conn):
        self.conn = conn

    def get_balance(self, user_id: str) -> float:
        return LedgerRepository(self.conn).get_balance(user_id)

    def get_ledger(self, user_id: str):
        return [dict(row) for row in LedgerRepository(self.conn).list_for_user(user_id)]
