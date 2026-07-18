"""
REST API layer, implemented with Python's stdlib http.server so the
project runs with zero `pip install`. In production this would be a
FastAPI/Flask app (see README) -- the routing here mirrors what those
route definitions would look like, kept intentionally thin: all logic
lives in app/services.py.

Run:
    python -m app.main
Then e.g.:
    curl -X POST localhost:8000/users -d '{"id":"john_doe","name":"John Doe"}'
"""

import json
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

from app.db import get_connection, init_db
from app.services import (
    AdvancePayoutService,
    BalanceService,
    ReconciliationService,
    WithdrawalService,
    now_iso,
)

DB_PATH = "payout_system.db"

ROUTES = [
    ("POST", re.compile(r"^/users$")),
    ("POST", re.compile(r"^/brands$")),
    ("POST", re.compile(r"^/sales$")),
    ("POST", re.compile(r"^/jobs/advance-payout$")),
    ("POST", re.compile(r"^/admin/sales/(?P<sale_id>[\w-]+)/status$")),
    ("POST", re.compile(r"^/admin/reconcile$")),
    ("GET", re.compile(r"^/users/(?P<user_id>[\w-]+)/balance$")),
    ("GET", re.compile(r"^/users/(?P<user_id>[\w-]+)/ledger$")),
    ("POST", re.compile(r"^/users/(?P<user_id>[\w-]+)/withdrawals$")),
    ("POST", re.compile(r"^/admin/payouts/(?P<payout_id>[\w-]+)/status$")),
]


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length))

    def _conn(self):
        return get_connection(DB_PATH)

    def _handle(self, method):
        for m, pattern in ROUTES:
            if m != method:
                continue
            match = pattern.match(self.path)
            if match:
                try:
                    return self._dispatch(method, self.path, match.groupdict())
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                except PermissionError as e:
                    return self._send(429, {"error": str(e)})
                except Exception as e:  # pragma: no cover
                    return self._send(500, {"error": f"internal error: {e}"})
        self._send(404, {"error": "not found"})

    def _dispatch(self, method, path, params):
        conn = self._conn()
        try:
            if path == "/users" and method == "POST":
                body = self._body()
                conn.execute(
                    "INSERT INTO users (id, name, created_at) VALUES (?, ?, ?)",
                    (body["id"], body["name"], now_iso()),
                )
                return self._send(201, {"id": body["id"]})

            if path == "/brands" and method == "POST":
                body = self._body()
                conn.execute(
                    "INSERT INTO brands (id, name) VALUES (?, ?)", (body["id"], body["name"])
                )
                return self._send(201, {"id": body["id"]})

            if path == "/sales" and method == "POST":
                body = self._body()
                import uuid

                sale_id = body.get("id") or f"sale_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """INSERT INTO sales (id, user_id, brand_id, earning, status, created_at)
                       VALUES (?, ?, ?, ?, 'pending', ?)""",
                    (sale_id, body["userId"], body["brand"], body["earning"], now_iso()),
                )
                return self._send(201, {"id": sale_id})

            if path == "/jobs/advance-payout" and method == "POST":
                result = AdvancePayoutService(conn).run()
                return self._send(200, result)

            if "sale_id" in params and method == "POST":
                body = self._body()
                ReconciliationService(conn).set_sale_status(params["sale_id"], body["status"])
                return self._send(200, {"sale_id": params["sale_id"], "status": body["status"]})

            if path == "/admin/reconcile" and method == "POST":
                result = ReconciliationService(conn).reconcile_all()
                return self._send(200, result)

            if "user_id" in params and path.endswith("/balance"):
                balance = BalanceService(conn).get_balance(params["user_id"])
                return self._send(200, {"user_id": params["user_id"], "balance": balance})

            if "user_id" in params and path.endswith("/ledger"):
                ledger = BalanceService(conn).get_ledger(params["user_id"])
                return self._send(200, {"user_id": params["user_id"], "ledger": ledger})

            if "user_id" in params and path.endswith("/withdrawals"):
                body = self._body()
                result = WithdrawalService(conn).initiate_withdrawal(
                    params["user_id"], body["amount"]
                )
                return self._send(201, result)

            if "payout_id" in params:
                body = self._body()
                result = WithdrawalService(conn).update_payout_status(
                    params["payout_id"], body["status"]
                )
                return self._send(200, result)

            return self._send(404, {"error": "unhandled route"})
        finally:
            conn.close()

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def log_message(self, fmt, *args):  # quieter server logs
        pass


def bootstrap_db(path=DB_PATH):
    conn = get_connection(path)
    init_db(conn)
    conn.close()


if __name__ == "__main__":
    bootstrap_db()
    server = HTTPServer(("0.0.0.0", 8000), Handler)
    print("Payout system API running on http://localhost:8000")
    server.serve_forever()
