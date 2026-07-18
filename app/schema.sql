-- ============================================================
-- Payout Management System - Database Schema (SQLite dialect)
-- Portable to Postgres/MySQL with minor type changes (see README).
-- ============================================================

CREATE TABLE IF NOT EXISTS users (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS brands (
    id   TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

-- A single affiliate sale line item.
CREATE TABLE IF NOT EXISTS sales (
    id              TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL REFERENCES users(id),
    brand_id        TEXT NOT NULL REFERENCES brands(id),
    earning         REAL NOT NULL CHECK (earning >= 0),
    status          TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')) DEFAULT 'pending',

    -- Advance payout tracking (idempotency guard lives here)
    advance_status  TEXT NOT NULL CHECK (advance_status IN ('none','transferred')) DEFAULT 'none',
    advance_amount  REAL NOT NULL DEFAULT 0,

    -- Reconciliation tracking (prevents double-processing final payout)
    reconciled      INTEGER NOT NULL DEFAULT 0,

    created_at      TEXT NOT NULL,
    reconciled_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_sales_user_status ON sales(user_id, status);
CREATE INDEX IF NOT EXISTS idx_sales_advance_status ON sales(advance_status);
CREATE INDEX IF NOT EXISTS idx_sales_reconciled ON sales(reconciled);

-- Append-only financial ledger. This is the single source of truth
-- for a user's withdrawable balance (balance = SUM(amount)).
-- Using a ledger instead of a mutable "balance" column gives us:
--   1. A full audit trail (who was credited/debited, why, when)
--   2. Natural handling of failed-payout reversal (Q2)
--   3. Safety under concurrent writers (append-only, no lost updates)
CREATE TABLE IF NOT EXISTS ledger_entries (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id),
    sale_id     TEXT REFERENCES sales(id),
    payout_id   TEXT REFERENCES payouts(id),
    entry_type  TEXT NOT NULL CHECK (entry_type IN (
                    'ADVANCE_PAYOUT',      -- +10% credited when advance is transferred
                    'RECON_APPROVED',      -- + (earning - advance) credited on approval
                    'RECON_REJECTED',      -- - advance clawed back on rejection
                    'WITHDRAWAL_DEBIT',    -- - amount debited when withdrawal is initiated
                    'WITHDRAWAL_REVERSAL'  -- + amount credited back if withdrawal fails/cancels/rejects
                )),
    amount      REAL NOT NULL,   -- signed: credits positive, debits negative
    description TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_user ON ledger_entries(user_id);
CREATE INDEX IF NOT EXISTS idx_ledger_sale ON ledger_entries(sale_id);

-- A withdrawal request/attempt.
CREATE TABLE IF NOT EXISTS payouts (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id),
    amount      REAL NOT NULL CHECK (amount > 0),
    status      TEXT NOT NULL CHECK (status IN (
                    'initiated','completed','failed','cancelled','rejected'
                )) DEFAULT 'initiated',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payouts_user_created ON payouts(user_id, created_at);
