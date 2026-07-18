import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.db import get_connection, init_db
from app.services import (
    AdvancePayoutService,
    BalanceService,
    ReconciliationService,
    WithdrawalService,
)


class BaseTestCase(unittest.TestCase):
    def setUp(self):
        self.conn = get_connection(":memory:")
        init_db(self.conn)
        self.conn.execute("INSERT INTO users VALUES ('u1', 'User One', datetime('now'))")
        self.conn.execute("INSERT INTO brands VALUES ('b1', 'Brand One')")

    def make_sale(self, sale_id, earning, status="pending"):
        self.conn.execute(
            "INSERT INTO sales (id, user_id, brand_id, earning, status, created_at) "
            "VALUES (?, 'u1', 'b1', ?, ?, datetime('now'))",
            (sale_id, earning, status),
        )


class TestAdvancePayout(BaseTestCase):
    def test_advance_is_10_percent(self):
        self.make_sale("s1", 30)
        AdvancePayoutService(self.conn).run()
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 3.0)

    def test_advance_never_double_paid_even_if_job_runs_many_times(self):
        self.make_sale("s1", 30)
        for _ in range(5):
            AdvancePayoutService(self.conn).run()
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 3.0)

    def test_only_pending_sales_are_eligible(self):
        self.make_sale("s1", 30, status="approved")
        result = AdvancePayoutService(self.conn).run()
        self.assertEqual(result["paid"], [])
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 0)


class TestReconciliation(BaseTestCase):
    def test_approved_case_from_assignment(self):
        # Earnings=30, advance=3 -> remaining = 27
        self.make_sale("s1", 30)
        AdvancePayoutService(self.conn).run()
        recon = ReconciliationService(self.conn)
        recon.set_sale_status("s1", "approved")
        result = recon.reconcile_all()
        self.assertEqual(result["reconciled"][0]["adjustment"], 27.0)
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 30.0)  # 3 advance + 27

    def test_rejected_case_from_assignment(self):
        # Earnings=50, advance=5 -> adjustment = -5
        self.make_sale("s1", 50)
        AdvancePayoutService(self.conn).run()
        recon = ReconciliationService(self.conn)
        recon.set_sale_status("s1", "rejected")
        result = recon.reconcile_all()
        self.assertEqual(result["reconciled"][0]["adjustment"], -5.0)
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 0.0)  # 5 advance - 5 clawback

    def test_full_worked_example_from_assignment(self):
        for sid in ("s1", "s2", "s3"):
            self.make_sale(sid, 40)
        AdvancePayoutService(self.conn).run()
        recon = ReconciliationService(self.conn)
        recon.set_sale_status("s1", "rejected")
        recon.set_sale_status("s2", "approved")
        recon.set_sale_status("s3", "approved")
        result = recon.reconcile_all()
        total_settlement = sum(r["adjustment"] for r in result["reconciled"])
        self.assertEqual(total_settlement, 68.0)
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 80.0)

    def test_reconciliation_is_idempotent(self):
        self.make_sale("s1", 30)
        AdvancePayoutService(self.conn).run()
        recon = ReconciliationService(self.conn)
        recon.set_sale_status("s1", "approved")
        recon.reconcile_all()
        recon.reconcile_all()  # run again -- must not double-credit
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 30.0)

    def test_cannot_transition_sale_status_twice(self):
        self.make_sale("s1", 30)
        recon = ReconciliationService(self.conn)
        recon.set_sale_status("s1", "approved")
        with self.assertRaises(ValueError):
            recon.set_sale_status("s1", "rejected")

    def test_sale_with_no_advance_paid_still_reconciles_correctly(self):
        # Sale approved before the advance job ever ran on it
        self.make_sale("s1", 30)
        recon = ReconciliationService(self.conn)
        recon.set_sale_status("s1", "approved")
        result = recon.reconcile_all()
        self.assertEqual(result["reconciled"][0]["adjustment"], 30.0)


class TestWithdrawals(BaseTestCase):
    def _fund_user(self, amount):
        self.conn.execute(
            "INSERT INTO ledger_entries (id, user_id, entry_type, amount, description, created_at) "
            "VALUES ('seed', 'u1', 'ADVANCE_PAYOUT', ?, 'seed', datetime('now'))",
            (amount,),
        )

    def test_cannot_withdraw_more_than_balance(self):
        self._fund_user(10)
        with self.assertRaises(ValueError):
            WithdrawalService(self.conn).initiate_withdrawal("u1", 20)

    def test_second_withdrawal_within_24h_blocked(self):
        self._fund_user(100)
        wd = WithdrawalService(self.conn)
        wd.initiate_withdrawal("u1", 10)
        with self.assertRaises(PermissionError):
            wd.initiate_withdrawal("u1", 10)

    def test_failed_withdrawal_credits_balance_back(self):
        self._fund_user(100)
        wd = WithdrawalService(self.conn)
        payout = wd.initiate_withdrawal("u1", 40)
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 60.0)
        wd.update_payout_status(payout["payout_id"], "failed")
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 100.0)

    def test_failed_withdrawal_does_not_block_retry(self):
        self._fund_user(100)
        wd = WithdrawalService(self.conn)
        payout = wd.initiate_withdrawal("u1", 40)
        wd.update_payout_status(payout["payout_id"], "cancelled")
        # should succeed immediately, no 24h block, since first one was cancelled
        retry = wd.initiate_withdrawal("u1", 40)
        self.assertEqual(retry["status"], "initiated")

    def test_double_status_update_does_not_double_credit(self):
        self._fund_user(100)
        wd = WithdrawalService(self.conn)
        payout = wd.initiate_withdrawal("u1", 40)
        wd.update_payout_status(payout["payout_id"], "failed")
        wd.update_payout_status(payout["payout_id"], "failed")  # duplicate webhook/retry
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 100.0)

    def test_completed_withdrawal_does_not_get_reversed(self):
        self._fund_user(100)
        wd = WithdrawalService(self.conn)
        payout = wd.initiate_withdrawal("u1", 40)
        wd.update_payout_status(payout["payout_id"], "completed")
        self.assertEqual(BalanceService(self.conn).get_balance("u1"), 60.0)


if __name__ == "__main__":
    unittest.main()
