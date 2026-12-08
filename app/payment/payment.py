#!/usr/bin/env python3
"""
ShopStore PAYMENT GATEWAY stub (Lab 10) - pretends to be an external card processor.
Python standard library only.

  POST /charge   {"card": "4242...", "amount_cents": 12345, "customer": "alice"}
        200 {"approved": true,  "transaction_id": "...", "gateway": "<name>@<pod>"}
        402 {"approved": false, "reason": "...",        "gateway": "..."}
  GET  /         statistics (JSON)        GET /healthz

Environment:
  PORT              listening port                            (default 8080)
  GATEWAY_NAME      name returned to the backend              (default FakePay)
  MAX_AMOUNT_CENTS  larger amounts are declined               (default 100000 = 1000.00)
  DECLINE_RATE      fraction (0..1) of random declines        (default 0)
Cards ending in 0002 are always declined ("insufficient funds"), cards ending in 0069 "stolen".
"""
import json
import os
import random
import secrets
import signal
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8080"))
NAME = os.environ.get("GATEWAY_NAME", "FakePay")
MAX_AMOUNT = int(os.environ.get("MAX_AMOUNT_CENTS", "100000"))
DECLINE_RATE = float(os.environ.get("DECLINE_RATE", "0") or 0)
HOSTNAME = socket.gethostname()
STATS = {"approved": 0, "declined": 0, "amount_cents": 0}
LOCK = threading.Lock()


def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} [{HOSTNAME}] {msg}", flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if self.path != "/healthz":
            log(f"{self.client_address[0]} {fmt % args}")

    def reply(self, obj, status=200):
        data = (json.dumps(obj) + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Served-By", HOSTNAME)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            return self.reply({"status": "ok"})
        with LOCK:
            return self.reply({"gateway": NAME, "pod": HOSTNAME, "max_amount_cents": MAX_AMOUNT,
                               "decline_rate": DECLINE_RATE, **STATS})

    def do_POST(self):
        if self.path != "/charge":
            return self.reply({"error": "not found"}, 404)
        try:
            b = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0) or 0)) or b"{}")
        except ValueError:
            return self.reply({"approved": False, "reason": "invalid JSON"}, 400)
        card, amount = str(b.get("card", "")), int(b.get("amount_cents", 0))
        gw = f"{NAME}@{HOSTNAME}"
        reason = None
        if card.endswith("0002"):
            reason = "insufficient funds"
        elif card.endswith("0069"):
            reason = "card reported stolen"
        elif amount > MAX_AMOUNT:
            reason = f"amount above the {MAX_AMOUNT / 100:.2f} limit"
        elif random.random() < DECLINE_RATE:
            reason = "random decline (DECLINE_RATE)"
        with LOCK:
            if reason:
                STATS["declined"] += 1
            else:
                STATS["approved"] += 1
                STATS["amount_cents"] += amount
        if reason:
            log(f"DECLINED {b.get('customer')!r} card ****{card[-4:]} {amount / 100:.2f}: {reason}")
            return self.reply({"approved": False, "reason": reason, "gateway": gw}, 402)
        txn = "txn_" + secrets.token_hex(6)
        log(f"APPROVED {b.get('customer')!r} card ****{card[-4:]} {amount / 100:.2f} -> {txn}")
        return self.reply({"approved": True, "transaction_id": txn, "gateway": gw})


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log(f"{NAME} payment gateway on port {PORT} (max {MAX_AMOUNT / 100:.2f}, decline rate {DECLINE_RATE})")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
