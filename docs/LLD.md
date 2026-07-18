# Low-Level Design — User Payout Management System

## 1. Overview

The system tracks affiliate **sales**, pays users a **10% advance** on
pending sales, and — once an admin **reconciles** each sale to
`approved`/`rejected` — settles the **final payout**, correctly
accounting for advances already paid. It also supports **withdrawals**,
a **24-hour withdrawal cooldown**, and **recovery of failed payouts**.

## 2. Entity-Relationship Diagram

```mermaid
erDiagram
    USERS ||--o{ SALES : has
    USERS ||--o{ PAYOUTS : requests
    USERS ||--o{ LEDGER_ENTRIES : owns
    BRANDS ||--o{ SALES : sold_under
    SALES ||--o{ LEDGER_ENTRIES : generates
    PAYOUTS ||--o{ LEDGER_ENTRIES : generates

    USERS {
        string id PK
        string name
        string created_at
    }
    BRANDS {
        string id PK
        string name
    }
    SALES {
        string id PK
        string user_id FK
        string brand_id FK
        real earning
        string status "pending|approved|rejected"
        string advance_status "none|transferred"
        real advance_amount
        int reconciled
        string created_at
        string reconciled_at
    }
    LEDGER_ENTRIES {
        string id PK
        string user_id FK
        string sale_id FK
        string payout_id FK
        string entry_type
        real amount "signed"
        string description
        string created_at
    }
    PAYOUTS {
        string id PK
        string user_id FK
        real amount
        string status "initiated|completed|failed|cancelled|rejected"
        string created_at
        string updated_at
    }
```

Full DDL: [`app/schema.sql`](../app/schema.sql).

## 3. Why a ledger instead of a `balance` column?

The naive design is `users.balance REAL`, mutated in place on every
event. It was rejected because:

- **No audit trail.** Finance/support cannot answer "why is this
  user's balance what it is" without one.
- **Race conditions.** `UPDATE users SET balance = balance + x` is
  safe for a single row under SQLite's serialized writes, but doesn't
  generalize to a sharded/horizontally-scaled store, and gives no way
  to detect a lost update after the fact.
- **Question 2 becomes awkward.** "Credit the failed payout amount
  back" is naturally *"insert a reversal entry"* in a ledger, vs.
  *"remember to subtract it back out"* with a mutable column (easy to
  get wrong, especially with retried webhooks).

Instead, `ledger_entries` is **append-only**, and
`balance = SUM(ledger_entries.amount) WHERE user_id = ?`. Every
credit/debit — advance payout, reconciliation adjustment, withdrawal
debit, withdrawal reversal — is one signed row referencing the
`sale_id`/`payout_id` that caused it. This is the standard
double-entry-inspired pattern used in real payments systems (Stripe's
`Balance Transactions`, for example).

Trade-off: reading a balance now costs an aggregation instead of a
point read. Mitigated with an index on `(user_id)` and, if this ever
needs to scale further, a periodic materialized "checkpoint balance"
row that later reads sum from (avoids re-scanning full history).

## 4. Idempotency (the assignment's explicit hard requirement)

Two operations must be safe to run repeatedly / concurrently without
double effects:

**a) Advance payout job.** Guarded at the SQL layer, not in
application code:

```sql
UPDATE sales
SET advance_status = 'transferred', advance_amount = ?
WHERE id = ? AND status = 'pending' AND advance_status = 'none'
```

`rowcount == 1` tells the caller *it* won the race and should write
the ledger entry; `rowcount == 0` means another run already handled
this sale, so it's skipped. This makes "the job runs twice" and "two
job instances run concurrently" behave identically — no double
advance is possible (see `SaleRepository.try_mark_advance_transferred`,
`AdvancePayoutService.run`).

**b) Reconciliation settlement.** Same pattern via the `reconciled`
flag (`try_mark_reconciled`), so re-running the reconciliation batch
job never double-settles a sale.

**c) Payout status webhooks.** A payment provider's callback for
"this withdrawal failed" can be retried/duplicated. The transition is
guarded to only fire `WHERE status = 'initiated'`
(`try_transition_status`), so a duplicate "failed" callback is a
no-op the second time, and the user's balance is never
double-credited.

All three follow the same principle: **the state transition and its
side effect are two different rows updated in the same DB
transaction, and the transition itself is a conditional UPDATE that
reports whether it fired.** This is optimistic-concurrency-safe
without needing external locks.

## 5. Business rule → implementation map

| Rule | Where | Notes |
|---|---|---|
| Advance = 10% of pending sale earning | `AdvancePayoutService.run` | `ADVANCE_RATE = 0.10`, rounded to 2 decimals |
| No double advance, even if job reruns | `SaleRepository.try_mark_advance_transferred` | atomic conditional UPDATE |
| Approved: payout = earning − advance | `ReconciliationService.reconcile_all` | `RECON_APPROVED` ledger entry |
| Rejected: adjustment = −advance | `ReconciliationService.reconcile_all` | `RECON_REJECTED` ledger entry |
| One withdrawal per 24h | `WithdrawalService.initiate_withdrawal` | checks `last_blocking_withdrawal`; only `initiated`/`completed` count |
| Failed/cancelled/rejected payout credits balance back, allows retry | `WithdrawalService.update_payout_status` | `WITHDRAWAL_REVERSAL` ledger entry; excluded from the 24h check since it's not `initiated`/`completed` anymore |

## 6. Class / module design (Python)

```
app/
  models.py        # thin dataclasses: User, Brand, Sale, LedgerEntry, Payout
  repositories.py  # SQL access only — SaleRepository, LedgerRepository, PayoutRepository
  services.py      # business rules — AdvancePayoutService, ReconciliationService,
                    #                  WithdrawalService, BalanceService
  db.py            # connection + transaction() context manager
  main.py          # HTTP routing layer (thin controllers, no business logic)
```

Layering: **API → Service → Repository → DB**. Services never write
raw SQL; repositories never contain business rules. This keeps the
reconciliation math, the idempotency guards, and the withdrawal rules
unit-testable without spinning up an HTTP server (see `tests/`).

## 7. API design

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/users` | create a user |
| `POST` | `/brands` | create a brand |
| `POST` | `/sales` | create a sale (defaults to `pending`) |
| `POST` | `/jobs/advance-payout` | run the advance payout batch job (idempotent) |
| `POST` | `/admin/sales/{id}/status` | admin reconciles one sale → `approved`/`rejected` |
| `POST` | `/admin/reconcile` | run the settlement batch job over all newly-finalized sales (idempotent) |
| `GET`  | `/users/{id}/balance` | current withdrawable balance |
| `GET`  | `/users/{id}/ledger` | full audit trail |
| `POST` | `/users/{id}/withdrawals` | initiate a withdrawal (enforces 24h rule + balance check) |
| `POST` | `/admin/payouts/{id}/status` | update withdrawal status → `completed`/`failed`/`cancelled`/`rejected` (auto-reverses balance for the latter three) |

In a production system, `/admin/*` routes would sit behind
authentication/RBAC; that's out of scope here but called out as a gap.

## 8. Edge cases & failure scenarios handled

1. **Advance-payout job runs multiple times / concurrently** → no double payment (§4a).
2. **Reconciliation batch runs multiple times** → no double settlement (§4b).
3. **Sale reconciled without ever getting an advance** (e.g. approved same-day) → `advance_amount` defaults to `0`, full earning is settled correctly (see `test_sale_with_no_advance_paid_still_reconciles_correctly`).
4. **Sale status transitioned twice** (e.g. approved → rejected) → rejected at the repository layer (`set_status` only allows `pending → X`); real-world "un-approving" a sale would need an explicit reversal workflow, not a silent overwrite.
5. **Withdrawal exceeds balance** → rejected with a clear error before any row is written.
6. **Second withdrawal within 24h** → rejected with a `retry_after` hint.
7. **Withdrawal fails/cancelled/rejected** → balance auto-restored, and — critically — that failed attempt does **not** count against the 24h cooldown, so the user can retry immediately (Question 2).
8. **Duplicate "payout failed" webhook** → second call is a no-op (guarded by `status = 'initiated'` transition), so the user is never double-credited.
9. **A payout already `completed`** → cannot later be "failed" and reversed (guarded the same way) — prevents fraud/bugs from clawing back a legitimately completed payout.
10. **Negative balance** — if a user withdraws before a later rejection claws back an advance, balance can go negative. This is allowed by design (it's a ledger, not a wallet with a floor) and simply blocks further withdrawals until earnings bring it positive. An alternative would be to disallow withdrawing un-reconciled advance money at all; noted as a product decision, not a technical constraint (see §9).

## 9. Trade-offs & things I'd revisit for production

- **SQLite → Postgres.** Chosen here purely so the project runs with
  zero setup / no network access for evaluation. The schema (`TEXT`
  PKs, explicit indexes, `CHECK` constraints) is written to port
  cleanly: swap `TEXT` PKs for `UUID`, `REAL` for `NUMERIC(12,2)`
  (floating point is fine for a demo, **not** fine for real money),
  and `sqlite3` for `psycopg2`/`asyncpg`.
- **Money as `float`.** Same caveat — production should use
  `Decimal`/fixed-point integer minor units (paise) to avoid rounding
  drift.
- **Advance payout against unreconciled money.** The business allows
  withdrawing 10% of money that might later be clawed back entirely
  (Case 2). That's a deliberate product trade-off (cash-flow support
  for affiliates) but it means the ledger can legitimately go
  negative — worth flagging to product/finance rather than "fixing"
  silently.
- **Stdlib `http.server` instead of FastAPI/Flask.** Used only to
  keep the submission runnable with zero `pip install` in a sandboxed
  environment. `main.py`'s routing is intentionally a thin
  controller layer so swapping in FastAPI is a mechanical change —
  the actual logic in `services.py` doesn't move.
- **Locking strategy.** SQLite's `BEGIN IMMEDIATE` + conditional
  `UPDATE` gives correctness for this demo's single-process
  concurrency. At real scale (multiple app servers), the same
  conditional-UPDATE pattern still works against Postgres/MySQL
  (it relies on row-level locking during the UPDATE, not on
  single-writer serialization), so the approach carries over without
  a redesign.
- **No auth layer.** Out of scope for the assignment; would add
  JWT/session auth + role checks on `/admin/*` before shipping.
