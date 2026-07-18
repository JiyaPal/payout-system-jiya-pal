# User Payout Management System

A Low-Level Design + working implementation of an affiliate payout
system: advance payouts, reconciliation-based final settlement,
withdrawal rate-limiting, and failed-payout recovery.

**Full design write-up:** [`docs/LLD.md`](docs/LLD.md)

## Why no external dependencies?

The entire implementation uses only the Python standard library
(`sqlite3` for storage, `http.server` for the REST API). This is a
deliberate choice so the evaluator can run it with **zero `pip
install`** — clone and run. See `docs/LLD.md §9` for how this would
be swapped for FastAPI + Postgres in production, and why the
architecture already supports that swap without touching business
logic.

## Requirements

- Python 3.9+ (no third-party packages needed)

## Quick start

### 1. Run the worked example from the assignment PDF

```bash
python demo.py
```

This recreates the exact scenario from the assignment (3 pending ₹40
sales → advance job run twice → reconciled as rejected/approved/approved)
and asserts the numbers match the assignment's expected output
(₹68 settlement, ₹80 cumulative balance — see `docs/LLD.md §"Full
worked example"` for why these are two different, both-correct
numbers). It also walks through the 24h withdrawal restriction and
failed-payout recovery (Question 2).

### 2. Run the test suite

```bash
python -m unittest discover -s tests -v
```

15 tests covering both worked examples from the PDF plus the edge
cases in `docs/LLD.md §8` (double-run idempotency, duplicate webhooks,
insufficient balance, 24h cooldown, failed-withdrawal retry, etc).

### 3. Run the HTTP API

```bash
python -m app.main
# Payout system API running on http://localhost:8000
```

Example session (reproduces the assignment's worked example over HTTP):

```bash
curl -X POST localhost:8000/users -d '{"id":"john_doe","name":"John Doe"}'
curl -X POST localhost:8000/brands -d '{"id":"brand_1","name":"Brand One"}'

curl -X POST localhost:8000/sales -d '{"id":"sale_1","userId":"john_doe","brand":"brand_1","earning":40}'
curl -X POST localhost:8000/sales -d '{"id":"sale_2","userId":"john_doe","brand":"brand_1","earning":40}'
curl -X POST localhost:8000/sales -d '{"id":"sale_3","userId":"john_doe","brand":"brand_1","earning":40}'

curl -X POST localhost:8000/jobs/advance-payout
curl localhost:8000/users/john_doe/balance          # -> 12.0

curl -X POST localhost:8000/admin/sales/sale_1/status -d '{"status":"rejected"}'
curl -X POST localhost:8000/admin/sales/sale_2/status -d '{"status":"approved"}'
curl -X POST localhost:8000/admin/sales/sale_3/status -d '{"status":"approved"}'
curl -X POST localhost:8000/admin/reconcile

curl localhost:8000/users/john_doe/balance          # -> 80.0
curl localhost:8000/users/john_doe/ledger           # full audit trail

curl -X POST localhost:8000/users/john_doe/withdrawals -d '{"amount":50}'
curl -X POST localhost:8000/users/john_doe/withdrawals -d '{"amount":10}'  # 429, blocked (24h rule)

curl -X POST localhost:8000/admin/payouts/{payout_id}/status -d '{"status":"failed"}'
curl -X POST localhost:8000/users/john_doe/withdrawals -d '{"amount":30}'  # succeeds immediately (Q2)
```

## Project structure

```
payout-system/
├── app/
│   ├── db.py            # connection + transaction management
│   ├── schema.sql        # full DDL with constraints & indexes
│   ├── models.py          # dataclasses
│   ├── repositories.py    # SQL data access layer
│   ├── services.py         # business rules (the core of the assignment)
│   └── main.py               # HTTP API (stdlib http.server)
├── tests/
│   └── test_services.py    # 15 unit tests
├── docs/
│   └── LLD.md                # full low-level design writeup
├── demo.py                     # runnable recreation of the PDF's example
└── README.md
```

## Key design decisions (summary — full detail in `docs/LLD.md`)

1. **Ledger-based balance** (`balance = SUM(ledger_entries.amount)`)
   instead of a mutable `users.balance` column — gives a full audit
   trail and makes "credit the failed payout back" (Question 2) a
   natural single INSERT rather than error-prone arithmetic.
2. **Idempotency via atomic conditional UPDATEs**, not
   application-level locks — the advance-payout job, the
   reconciliation job, and payout-status webhooks are all safe to run
   repeatedly or concurrently without double-processing.
3. **Layered architecture** (API → Service → Repository → DB) so all
   business logic is unit-testable without an HTTP server.

## Submission note

Source is provided here in full for review. To publish as required
by the assignment, push this folder to a new public GitHub repo:

```bash
cd payout-system
git init
git add .
git commit -m "User Payout Management System - LLD + implementation"
git branch -M main
git remote add origin https://github.com/<your-username>/<repo-name>.git
git push -u origin main
```
