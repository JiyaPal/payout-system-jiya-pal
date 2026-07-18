"""
Repository layer: the only place that writes raw SQL.
Services depend on these, never on sqlite3 directly.
"""

import sqlite3
from typing import List, Optional


class SaleRepository:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def create(self, id, user_id, brand_id, earning, created_at, status="pending"):
        self.conn.execute(
            """INSERT INTO sales (id, user_id, brand_id, earning, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (id, user_id, brand_id, earning, status, created_at),
        )

    def get(self, sale_id) -> Optional[sqlite3.Row]:
        cur = self.conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,))
        return cur.fetchone()

    def list_pending_without_advance(self) -> List[sqlite3.Row]:
        """Sales eligible for an advance payout right now."""
        cur = self.conn.execute(
            "SELECT * FROM sales WHERE status = 'pending' AND advance_status = 'none'"
        )
        return cur.fetchall()

    def try_mark_advance_transferred(self, sale_id, advance_amount) -> bool:
        """
        Atomically flips advance_status none -> transferred.
        Returns True iff THIS call performed the transition (idempotency
        guard: re-running the job never double-pays a sale, even if two
        job instances race on the same row).
        """
        cur = self.conn.execute(
            """UPDATE sales
               SET advance_status = 'transferred', advance_amount = ?
               WHERE id = ? AND status = 'pending' AND advance_status = 'none'""",
            (advance_amount, sale_id),
        )
        return cur.rowcount == 1

    def list_unreconciled_finalized(self) -> List[sqlite3.Row]:
        """Sales that are approved/rejected but not yet reconciled financially."""
        cur = self.conn.execute(
            """SELECT * FROM sales
               WHERE status IN ('approved', 'rejected') AND reconciled = 0"""
        )
        return cur.fetchall()

    def set_status(self, sale_id, status) -> bool:
        """Admin transition: pending -> approved/rejected."""
        cur = self.conn.execute(
            """UPDATE sales SET status = ?
               WHERE id = ? AND status = 'pending' AND status != ?""",
            (status, sale_id, status),
        )
        # allow pending->approved/rejected only
        return cur.rowcount == 1

    def try_mark_reconciled(self, sale_id, reconciled_at) -> bool:
        cur = self.conn.execute(
            """UPDATE sales SET reconciled = 1, reconciled_at = ?
               WHERE id = ? AND reconciled = 0""",
            (reconciled_at, sale_id),
        )
        return cur.rowcount == 1


class LedgerRepository:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def add_entry(self, id, user_id, sale_id, payout_id, entry_type, amount, description, created_at):
        self.conn.execute(
            """INSERT INTO ledger_entries
               (id, user_id, sale_id, payout_id, entry_type, amount, description, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (id, user_id, sale_id, payout_id, entry_type, amount, description, created_at),
        )

    def get_balance(self, user_id) -> float:
        cur = self.conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS balance FROM ledger_entries WHERE user_id = ?",
            (user_id,),
        )
        return cur.fetchone()["balance"]

    def list_for_user(self, user_id):
        cur = self.conn.execute(
            "SELECT * FROM ledger_entries WHERE user_id = ? ORDER BY created_at ASC",
            (user_id,),
        )
        return cur.fetchall()


class PayoutRepository:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def create(self, id, user_id, amount, created_at, status="initiated"):
        self.conn.execute(
            """INSERT INTO payouts (id, user_id, amount, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (id, user_id, amount, status, created_at, created_at),
        )

    def get(self, payout_id) -> Optional[sqlite3.Row]:
        cur = self.conn.execute("SELECT * FROM payouts WHERE id = ?", (payout_id,))
        return cur.fetchone()

    def last_blocking_withdrawal(self, user_id) -> Optional[sqlite3.Row]:
        """
        Most recent withdrawal that counts against the 24h rate limit.
        Only 'initiated' or 'completed' withdrawals count -- a failed/
        cancelled/rejected withdrawal must NOT block the user's next
        attempt (Q2 requirement).
        """
        cur = self.conn.execute(
            """SELECT * FROM payouts
               WHERE user_id = ? AND status IN ('initiated', 'completed')
               ORDER BY created_at DESC LIMIT 1""",
            (user_id,),
        )
        return cur.fetchone()

    def try_transition_status(self, payout_id, new_status, updated_at) -> bool:
        """
        Only allow transitioning OUT of 'initiated'. This guards against
        e.g. a duplicate webhook marking an already-reversed payout as
        failed twice, which would double-credit the user.
        """
        cur = self.conn.execute(
            """UPDATE payouts SET status = ?, updated_at = ?
               WHERE id = ? AND status = 'initiated'""",
            (new_status, updated_at, payout_id),
        )
        return cur.rowcount == 1
