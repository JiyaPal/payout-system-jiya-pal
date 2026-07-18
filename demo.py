"""
Recreates the exact worked example from the assignment PDF:

3 pending sales of ₹40 each for john_doe/brand_1
  -> advance payout job runs (twice, to prove idempotency)
  -> admin reconciles: 1 rejected, 2 approved
  -> expected final total payout = ₹68

Run: python demo.py
"""

from app.db import get_connection, init_db
from app.services import (
    AdvancePayoutService,
    BalanceService,
    ReconciliationService,
    WithdrawalService,
)

DB_PATH = ":memory:"


def section(title):
    print(f"\n{'=' * 60}\n{title}\n{'=' * 60}")


def main():
    conn = get_connection(DB_PATH)
    init_db(conn)

    conn.execute("INSERT INTO users VALUES ('john_doe', 'John Doe', datetime('now'))")
    conn.execute("INSERT INTO brands VALUES ('brand_1', 'Brand One')")

    section("1. Three pending sales created (₹40 each)")
    sale_ids = []
    for i in range(3):
        sid = f"sale_{i+1}"
        conn.execute(
            "INSERT INTO sales (id, user_id, brand_id, earning, status, created_at) "
            "VALUES (?, 'john_doe', 'brand_1', 40, 'pending', datetime('now'))",
            (sid,),
        )
        sale_ids.append(sid)
    print("Created:", sale_ids)

    section("2. Advance payout job runs")
    result = AdvancePayoutService(conn).run()
    print("Run #1:", result)
    balance = BalanceService(conn).get_balance("john_doe")
    print(f"Balance after advance: ₹{balance}  (expected ₹12.0)")
    assert balance == 12.0

    section("3. Advance payout job runs AGAIN (must be a no-op)")
    result2 = AdvancePayoutService(conn).run()
    print("Run #2:", result2)
    balance = BalanceService(conn).get_balance("john_doe")
    print(f"Balance still: ₹{balance}  (must remain ₹12.0 -- no double payment)")
    assert balance == 12.0

    section("4. Admin reconciles: sale_1 rejected, sale_2 & sale_3 approved")
    recon = ReconciliationService(conn)
    recon.set_sale_status("sale_1", "rejected")
    recon.set_sale_status("sale_2", "approved")
    recon.set_sale_status("sale_3", "approved")
    recon_result = recon.reconcile_all()
    for r in recon_result["reconciled"]:
        print(r)

    settlement_total = sum(r["adjustment"] for r in recon_result["reconciled"])
    print(f"\nReconciliation settlement total: ₹{settlement_total}  "
          f"(expected ₹68.0 -- this is the assignment's 'Final Payout' figure)")
    assert settlement_total == 68.0, f"expected 68.0, got {settlement_total}"

    section("5. Cumulative withdrawable balance")
    balance = BalanceService(conn).get_balance("john_doe")
    print(f"Total balance: ₹{balance}  = ₹12 advance already paid + ₹68 reconciliation settlement")
    print("(This equals the true value of the 2 approved ₹40 sales -- the rejected sale contributes ₹0)")
    assert balance == 80.0, f"expected 80.0, got {balance}"

    section("6. Full ledger (audit trail)")
    for entry in BalanceService(conn).get_ledger("john_doe"):
        print(f"  {entry['entry_type']:20s} {entry['amount']:+7.2f}  {entry['description']}")

    section("7. Withdrawal flow + 24h restriction")
    wd = WithdrawalService(conn)
    withdrawal = wd.initiate_withdrawal("john_doe", 50)
    print("Withdrawal initiated:", withdrawal)
    print(f"Balance after withdrawal: ₹{BalanceService(conn).get_balance('john_doe')}")

    try:
        wd.initiate_withdrawal("john_doe", 10)
        print("ERROR: second withdrawal should have been blocked!")
    except PermissionError as e:
        print(f"Second withdrawal correctly blocked: {e}")

    section("8. Failed payout recovery (Question 2)")
    print(f"Balance before failure: ₹{BalanceService(conn).get_balance('john_doe')}")
    wd.update_payout_status(withdrawal["payout_id"], "failed")
    print(f"Balance after marking withdrawal FAILED: ₹{BalanceService(conn).get_balance('john_doe')}")
    print("(₹50 credited back to withdrawable balance, as required)")

    retry = wd.initiate_withdrawal("john_doe", 30)
    print("Retry withdrawal after failure succeeded:", retry)
    print("(A failed withdrawal does NOT count against the 24h cooldown)")

    section("ALL ASSERTIONS PASSED ✅")


if __name__ == "__main__":
    main()
