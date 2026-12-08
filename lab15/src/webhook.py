#!/usr/bin/env python3
"""
promotion-webhook - a VALIDATING ADMISSION WEBHOOK for ShopStore Promotions (Lab 14), written
with the Python standard library only.

The API server sends an AdmissionReview (JSON) for every CREATE/UPDATE of a Promotion; we answer
allowed: true/false (+ a message, + optional warnings shown by kubectl).

Rules (business policy that a CRD schema cannot express):
  * a discount above MAX_UNAPPROVED (default 50) % needs the annotation shop.example.com/approved-by
  * a promotion may not last more than MAX_DAYS (default 92) days
  * warning (still allowed) above WARN_ABOVE (default 30) %

Environment: PORT (8443), TLS_CERT (/tls/tls.crt), TLS_KEY (/tls/tls.key), MAX_UNAPPROVED, MAX_DAYS, WARN_ABOVE
"""
import datetime
import json
import os
import socket
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8443"))
MAX_UNAPPROVED = int(os.environ.get("MAX_UNAPPROVED", "50"))
MAX_DAYS = int(os.environ.get("MAX_DAYS", "92"))
WARN_ABOVE = int(os.environ.get("WARN_ABOVE", "30"))
APPROVAL = "shop.example.com/approved-by"
HOSTNAME = socket.gethostname()


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} [{HOSTNAME}] {msg}", flush=True)


def validate(obj):
    """Return (allowed, message, warnings)."""
    spec = obj.get("spec", {})
    ann = obj.get("metadata", {}).get("annotations") or {}
    pct = int(spec.get("discountPercent", 0))
    warnings = []
    if pct > MAX_UNAPPROVED and not ann.get(APPROVAL):
        return False, (f"a discount of {pct}% (> {MAX_UNAPPROVED}%) must be approved: "
                       f"add the annotation {APPROVAL}=<manager>"), warnings
    try:
        days = (datetime.date.fromisoformat(spec["endDate"]) - datetime.date.fromisoformat(spec["startDate"])).days
    except (KeyError, ValueError):
        days = 0                      # the CRD schema already rejects malformed dates
    if days > MAX_DAYS:
        return False, f"a promotion may last at most {MAX_DAYS} days (this one: {days})", warnings
    if pct > WARN_ABOVE:
        warnings.append(f"{pct}% is a large discount - double-check the margin")
    if ann.get(APPROVAL):
        warnings.append(f"approved by {ann[APPROVAL]}")
    return True, "", warnings


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def reply(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):                         # readiness / liveness
        self.reply({"status": "ok"})

    def do_POST(self):
        review = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        req = review["request"]
        obj = req.get("object") or {}
        name = f'{req.get("namespace")}/{obj.get("metadata", {}).get("name", req.get("name"))}'
        allowed, message, warnings = validate(obj)
        log(f'{req["operation"]} promotion {name} by {req["userInfo"]["username"]}: '
            f'{"ALLOWED" if allowed else "DENIED - " + message}')
        resp = {"uid": req["uid"], "allowed": allowed}
        if not allowed:
            resp["status"] = {"code": 403, "reason": "Forbidden", "message": message}
        if warnings:
            resp["warnings"] = warnings
        self.reply({"apiVersion": "admission.k8s.io/v1", "kind": "AdmissionReview", "response": resp})


def main():
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    cert, key = os.environ.get("TLS_CERT", "/tls/tls.crt"), os.environ.get("TLS_KEY", "/tls/tls.key")
    if os.path.exists(cert):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        log(f"HTTPS on port {PORT}")
    else:
        log(f"WARNING: no certificate at {cert} - plain HTTP on port {PORT} (the API server will refuse it)")
    srv.serve_forever()


if __name__ == "__main__":
    main()
