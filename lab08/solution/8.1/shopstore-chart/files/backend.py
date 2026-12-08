#!/usr/bin/env python3
"""
ShopStore BACKEND - business logic as a JSON REST API, data in a MongoDB replica set.
Used from Lab 7.5 onwards (namespace shopstore-be). Stateless: run as many replicas as you like.

Dependencies: Python standard library + pymongo (installed by an initContainer into /deps).

Environment:
  PORT            listening port                 (default 8080)
  MONGO_URI       MongoDB connection string      (default mongodb://localhost:27017/?replicaSet=rs0)
  MONGO_DB        database name                  (default shopstore)
  APP_VERSION     version string                 (default 2.0)
  ADMIN_PASSWORD  password of 'admin' (first start only, default admin)
  PAYMENT_URL     base URL of an external payment gateway (Lab 10), e.g. http://payment:8080
                  - empty (default): payments are approved/declined locally
  FAULT_RATE      fraction (0..1) of /api requests answered with an injected HTTP 500 (Lab 11)
  FAULT_DELAY_MS  extra latency added to every /api request, in ms (Lab 11)
  PROMOTIONS_FILE JSON written by the Promotion controller (Lab 14): discounts applied to the
                  cart and at checkout (default /promotions/promotions.json; ignored if absent)

API (all JSON; authenticate with header  X-Session-Token: <token>):
  GET  /healthz  /readyz  /info  /metrics (Prometheus text format, Lab 13)
  POST /api/register {username,password} -> {token,username,is_admin}
  POST /api/login    {username,password} -> {token,username,is_admin}
  POST /api/logout
  GET  /api/me
  GET  /api/products[?gender=&category=&low=N]      GET /api/products/<id>
  GET  /api/cart                                      POST /api/cart {product_id, qty, mode: add|set}
  POST /api/checkout {holder, card, expiry, cvv}      GET /api/orders
  GET  /api/admin/stock                               POST /api/admin/stock {product_id, delta}
"""
import datetime
import hashlib
import hmac
import json
import os
import platform
import random
import re
import secrets
import threading
import signal
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pymongo
from pymongo import MongoClient, ReturnDocument

PORT = int(os.environ.get("PORT", "8080"))
MONGO_URI = os.environ.get("MONGO_URI", "mongodb://localhost:27017/?replicaSet=rs0")
MONGO_DB = os.environ.get("MONGO_DB", "shopstore")
APP_VERSION = os.environ.get("APP_VERSION", "2.0")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin")
PAYMENT_URL = os.environ.get("PAYMENT_URL", "").rstrip("/")
FAULT_RATE = float(os.environ.get("FAULT_RATE", "0") or 0)
FAULT_DELAY_MS = int(os.environ.get("FAULT_DELAY_MS", "0") or 0)
PROMOTIONS_FILE = os.environ.get("PROMOTIONS_FILE", "/promotions/promotions.json")
HOSTNAME = socket.gethostname()
STARTED = time.time()

SEED_PRODUCTS = [  # same catalogue as the monolith
    ("M-TR-001", "men", "trousers", "Classic Chinos", 4999, 10, "Slim-fit cotton chinos, beige."),
    ("M-TR-002", "men", "trousers", "Denim Jeans", 5999, 8, "Straight-leg indigo jeans."),
    ("M-TR-003", "men", "trousers", "Cargo Pants", 4499, 2, "Six-pocket outdoor trousers."),
    ("M-UP-001", "men", "underpants", "Cotton Boxers (3-pack)", 1999, 20, "Breathable cotton boxers."),
    ("M-UP-002", "men", "underpants", "Sport Briefs", 1499, 15, "Moisture-wicking briefs."),
    ("M-SH-001", "men", "shoes", "Leather Oxfords", 8999, 5, "Brown leather lace-ups."),
    ("M-SH-002", "men", "shoes", "Running Trainers", 7499, 6, "Lightweight running shoes."),
    ("M-SO-001", "men", "socks", "Wool Socks", 999, 30, "Warm merino wool socks."),
    ("M-SO-002", "men", "socks", "Ankle Socks (5-pack)", 1299, 25, "Everyday ankle socks."),
    ("W-DR-001", "women", "dresses", "Summer Dress", 5499, 7, "Floral print midi dress."),
    ("W-DR-002", "women", "dresses", "Little Black Dress", 6999, 4, "Timeless evening dress."),
    ("W-DR-003", "women", "dresses", "Wrap Dress", 5999, 1, "Jersey wrap dress, navy."),
    ("W-SK-001", "women", "skirts", "Pleated Skirt", 3999, 9, "Knee-length pleated skirt."),
    ("W-SK-002", "women", "skirts", "Denim Mini Skirt", 3499, 6, "Classic blue denim."),
    ("W-UW-001", "women", "underwear", "Cotton Briefs (3-pack)", 1799, 20, "Soft everyday briefs."),
    ("W-UW-002", "women", "underwear", "Lace Bralette", 2499, 10, "Unpadded lace bralette."),
    ("W-SH-001", "women", "shoes", "Ankle Boots", 9499, 5, "Suede ankle boots."),
    ("W-SH-002", "women", "shoes", "Ballet Flats", 4999, 8, "Comfortable leather flats."),
    ("W-SH-003", "women", "shoes", "Trainers", 6999, 3, "White everyday trainers."),
]

client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000, appname=f"shopstore-be/{HOSTNAME}")
mdb = client[MONGO_DB]


def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} [{HOSTNAME}] {msg}", flush=True)


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def hash_pw(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()


# --------------------------------------------------------------------------------------
# Minimal Prometheus metrics (text exposition format, no client library needed)
# --------------------------------------------------------------------------------------
class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = {}        # (method, route, code) -> count
        self.counters = {"orders": 0, "order_amount_cents": 0, "payment_declined": 0,
                         "payment_errors": 0, "injected_faults": 0}

    def request(self, method, route, code):
        with self.lock:
            k = (method, route, str(code))
            self.requests[k] = self.requests.get(k, 0) + 1

    def inc(self, name, value=1):
        with self.lock:
            self.counters[name] += value

    def render(self):
        out = ["# HELP shopstore_http_requests_total HTTP requests handled by this backend Pod",
               "# TYPE shopstore_http_requests_total counter"]
        with self.lock:
            for (m, r, c), n in sorted(self.requests.items()):
                out.append(f'shopstore_http_requests_total{{method="{m}",route="{r}",code="{c}"}} {n}')
            for name, help_ in (("orders", "Orders paid"), ("order_amount_cents", "Total amount of paid orders (cents)"),
                                ("payment_declined", "Payments declined"), ("payment_errors", "Payment gateway errors"),
                                ("injected_faults", "Requests failed on purpose by FAULT_RATE")):
                out += [f"# HELP shopstore_{name}_total {help_}", f"# TYPE shopstore_{name}_total counter",
                        f"shopstore_{name}_total {self.counters[name]}"]
        # gauges read from the database at scrape time (identical on every backend Pod)
        out += ["# HELP shopstore_product_stock Current stock of each product",
                "# TYPE shopstore_product_stock gauge"]
        for p in mdb.products.find({}, {"sku": 1, "gender": 1, "category": 1, "stock": 1}):
            out.append(f'shopstore_product_stock{{sku="{p["sku"]}",gender="{p["gender"]}",'
                       f'category="{p["category"]}"}} {p["stock"]}')
        out += ["# HELP shopstore_users Registered users", "# TYPE shopstore_users gauge",
                f"shopstore_users {mdb.users.estimated_document_count()}"]
        return "\n".join(out) + "\n"


METRICS = Metrics()


def promotions():
    try:
        with open(PROMOTIONS_FILE, encoding="utf-8") as f:
            return json.load(f).get("promotions", [])
    except (OSError, ValueError):
        return []


def discount_for(product, promos):
    """Best discount (percent) of the active promotions matching the product."""
    best = 0
    for pr in promos:
        if pr.get("gender") and pr["gender"] != product["gender"]:
            continue
        if pr.get("category") and pr["category"] != product["category"]:
            continue
        best = max(best, int(pr.get("discountPercent", 0)))
    return best


def route_template(path):
    """/api/products/12 -> /api/products/{id}  (keeps the number of label values small)"""
    return re.sub(r"/\d+(?=/|$)", "/{id}", path)


class ApiError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


def init_db():
    """Idempotent: several backend replicas may run this at the same time."""
    for attempt in range(60):
        try:
            client.admin.command("ping")
            break
        except Exception as e:
            log(f"waiting for MongoDB ({e.__class__.__name__})... attempt {attempt + 1}")
            time.sleep(5)
    for i, (sku, gender, cat, name, price, stock, desc) in enumerate(SEED_PRODUCTS, start=1):
        mdb.products.update_one({"_id": i}, {"$setOnInsert": {
            "sku": sku, "gender": gender, "category": cat, "name": name,
            "price_cents": price, "stock": stock, "description": desc}}, upsert=True)
    salt = secrets.token_hex(8)
    mdb.users.update_one({"_id": "admin"}, {"$setOnInsert": {
        "pw_hash": hash_pw(ADMIN_PASSWORD, salt), "salt": salt, "is_admin": True, "created": now()}}, upsert=True)
    mdb.sessions.create_index("created_at", expireAfterSeconds=7 * 24 * 3600)
    log(f"database ready: {mdb.products.count_documents({})} products, {mdb.users.count_documents({})} users")


def product_out(p):
    p = dict(p)
    p["id"] = p.pop("_id")
    return p


# --------------------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "ShopStore-BE/" + APP_VERSION

    def log_message(self, fmt, *args):
        if not self.path.startswith(("/healthz", "/readyz")):
            log(f"{self.client_address[0]} {fmt % args}")

    def reply(self, obj, status=200, raw=None, ctype="application/json"):
        data = raw.encode() if raw is not None else (json.dumps(obj, indent=1) + "\n").encode()
        if getattr(self, "_route", None):
            METRICS.request(self.command, self._route, status)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Served-By", HOSTNAME)
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except ValueError:
            raise ApiError(400, "invalid JSON")

    def user(self, required=True):
        tok = self.headers.get("X-Session-Token", "")
        s = mdb.sessions.find_one({"_id": tok}) if tok else None
        u = mdb.users.find_one({"_id": s["username"]}) if s else None
        if required and not u:
            raise ApiError(401, "not logged in")
        return u

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method):
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        p = url.path.rstrip("/") or "/"
        self._route = route_template(p) if p.startswith("/api/") else None
        try:
            if p == "/healthz":
                return self.reply({"status": "ok"})
            if p == "/metrics":
                return self.reply(None, raw=METRICS.render(), ctype="text/plain; version=0.0.4")
            if self._route and (FAULT_DELAY_MS or FAULT_RATE):      # Lab 11: fault injection
                time.sleep(FAULT_DELAY_MS / 1000)
                if random.random() < FAULT_RATE:
                    METRICS.inc("injected_faults")
                    raise ApiError(500, "injected fault (FAULT_RATE)")
            if p == "/readyz":
                client.admin.command("ping")
                return self.reply({"status": "ready"})
            if p == "/info":
                return self.reply(self.info())
            key = (method, p)
            if key == ("POST", "/api/register"):
                return self.register(self.body())
            if key == ("POST", "/api/login"):
                return self.login(self.body())
            if key == ("POST", "/api/logout"):
                mdb.sessions.delete_one({"_id": self.headers.get("X-Session-Token", "")})
                return self.reply({"ok": True})
            if key == ("GET", "/api/me"):
                u = self.user()
                return self.reply({"username": u["_id"], "is_admin": u.get("is_admin", False)})
            if key == ("GET", "/api/products"):
                return self.products(q)
            if method == "GET" and p.startswith("/api/products/") and p.rsplit("/", 1)[1].isdigit():
                prod = mdb.products.find_one({"_id": int(p.rsplit("/", 1)[1])})
                if not prod:
                    raise ApiError(404, "no such product")
                return self.reply(product_out(prod))
            if key == ("GET", "/api/cart"):
                return self.reply(self.cart(self.user()))
            if key == ("POST", "/api/cart"):
                return self.cart_update(self.user(), self.body())
            if key == ("POST", "/api/checkout"):
                return self.checkout(self.user(), self.body())
            if key == ("GET", "/api/orders"):
                u = self.user()
                orders = list(mdb.orders.find({"username": u["_id"]}).sort("_id", -1))
                for o in orders:
                    o["id"] = o.pop("_id")
                return self.reply(orders)
            if key == ("GET", "/api/admin/stock"):
                self.admin()
                prods = [product_out(x) for x in mdb.products.find().sort([("gender", 1), ("category", 1), ("name", 1)])]
                logs = list(mdb.stock_log.find({}, {"_id": 0}).sort("created", -1).limit(15))
                return self.reply({"products": prods, "log": logs})
            if key == ("POST", "/api/admin/stock"):
                u = self.admin()
                b = self.body()
                pid, delta = int(b.get("product_id", 0)), int(b.get("delta", 0))
                prod = mdb.products.find_one_and_update(
                    {"_id": pid}, [{"$set": {"stock": {"$max": [0, {"$add": ["$stock", delta]}]}}}],
                    return_document=ReturnDocument.AFTER)
                if not prod:
                    raise ApiError(404, "no such product")
                mdb.stock_log.insert_one({"sku": prod["sku"], "delta": delta, "created": now(),
                                          "reason": f"manual adjustment by {u['_id']}"})
                log(f"stock of {prod['sku']} adjusted by {delta:+d}")
                return self.reply(product_out(prod))
            raise ApiError(404, f"no route for {method} {p}")
        except ApiError as e:
            self.reply({"error": e.msg}, e.status)
        except pymongo.errors.PyMongoError as e:
            log(f"MongoDB ERROR {e!r}")
            self.reply({"error": f"database unavailable: {e.__class__.__name__}"}, 503)
        except Exception as e:
            log(f"ERROR {e!r}")
            self.reply({"error": str(e)}, 500)

    # ---- handlers ------------------------------------------------------------------
    def info(self):
        primary = client.primary          # (host, port) of the current PRIMARY, or None
        return {"hostname": HOSTNAME, "app_version": APP_VERSION, "python": platform.python_version(),
                "pymongo": pymongo.version, "uptime_seconds": int(time.time() - STARTED),
                "mongo_primary": f"{primary[0]}:{primary[1]}" if primary else None,
                "mongo_secondaries": sorted(f"{h}:{p}" for h, p in client.secondaries),
                "counts": {c: mdb[c].estimated_document_count() for c in ("users", "products", "orders")}}

    def admin(self):
        u = self.user()
        if not u.get("is_admin"):
            raise ApiError(403, "admin only")
        return u

    def new_session(self, username, is_admin):
        token = secrets.token_hex(16)
        mdb.sessions.insert_one({"_id": token, "username": username,
                                 "created_at": datetime.datetime.now(datetime.timezone.utc)})
        return self.reply({"token": token, "username": username, "is_admin": bool(is_admin)})

    def login(self, b):
        u = mdb.users.find_one({"_id": b.get("username", "")})
        if not u or not hmac.compare_digest(u["pw_hash"], hash_pw(b.get("password", ""), u["salt"])):
            log(f"failed login for {b.get('username', '')!r}")
            raise ApiError(401, "Invalid username or password")
        log(f"user {u['_id']!r} logged in")
        return self.new_session(u["_id"], u.get("is_admin"))

    def register(self, b):
        name, pw = str(b.get("username", "")).strip(), str(b.get("password", ""))
        if not name.isalnum() or len(name) > 30 or len(pw) < 3:
            raise ApiError(400, "Username must be alphanumeric (max 30), password at least 3 characters")
        salt = secrets.token_hex(8)
        try:
            mdb.users.insert_one({"_id": name, "pw_hash": hash_pw(pw, salt), "salt": salt,
                                  "is_admin": False, "created": now()})
        except pymongo.errors.DuplicateKeyError:
            raise ApiError(409, "That username is taken")
        log(f"new user {name!r} registered")
        return self.new_session(name, False)

    def products(self, q):
        f = {}
        if q.get("gender"):
            f["gender"] = q["gender"]
        if q.get("category"):
            f["category"] = q["category"]
        cur = mdb.products.find(f)
        if q.get("low"):  # the N products with the lowest (non-zero) stock
            cur = mdb.products.find({**f, "stock": {"$gt": 0}}).sort("stock", 1).limit(int(q["low"]))
        else:
            cur = cur.sort([("category", 1), ("name", 1)])
        return self.reply([product_out(p) for p in cur])

    def cart(self, u):
        c = mdb.carts.find_one({"_id": u["_id"]}) or {"items": {}}
        items, total, promos = [], 0, promotions()
        for pid, qty in c["items"].items():
            p = mdb.products.find_one({"_id": int(pid)})
            if p:
                pct = discount_for(p, promos)
                price = p["price_cents"] * (100 - pct) // 100       # Lab 14 promotions
                items.append({**product_out(p), "qty": qty, "list_price_cents": p["price_cents"],
                              "discount_percent": pct, "price_cents": price})
                total += qty * price
        return {"items": sorted(items, key=lambda i: i["name"]), "total_cents": total}

    def cart_update(self, u, b):
        pid, qty, mode = int(b.get("product_id", 0)), int(b.get("qty", 1)), b.get("mode", "add")
        if not mdb.products.find_one({"_id": pid}):
            raise ApiError(404, "no such product")
        if mode == "set" and qty <= 0:
            mdb.carts.update_one({"_id": u["_id"]}, {"$unset": {f"items.{pid}": ""}})
        elif mode == "set":
            mdb.carts.update_one({"_id": u["_id"]}, {"$set": {f"items.{pid}": qty}}, upsert=True)
        else:
            mdb.carts.update_one({"_id": u["_id"]}, {"$inc": {f"items.{pid}": max(1, qty)}}, upsert=True)
        return self.reply(self.cart(u))

    def checkout(self, u, b):
        card = "".join(ch for ch in str(b.get("card", "")) if ch.isdigit())
        cvv = str(b.get("cvv", ""))
        if len(card) != 16:
            raise ApiError(400, "Card number must have 16 digits")
        if not (len(cvv) == 3 and cvv.isdigit()):
            raise ApiError(400, "CVV must be 3 digits")
        if not PAYMENT_URL and card == "4000000000000002":
            log(f"payment DECLINED for {u['_id']!r}")
            METRICS.inc("payment_declined")
            raise ApiError(402, "Payment declined by the (fake) bank")
        cart = self.cart(u)
        if not cart["items"]:
            raise ApiError(400, "Your cart is empty")
        # Reserve stock item by item with CONDITIONAL updates (stock >= qty); undo on failure.
        done = []
        for i in cart["items"]:
            r = mdb.products.update_one({"_id": i["id"], "stock": {"$gte": i["qty"]}}, {"$inc": {"stock": -i["qty"]}})
            if r.modified_count != 1:
                for pid, qty in done:
                    mdb.products.update_one({"_id": pid}, {"$inc": {"stock": qty}})
                raise ApiError(409, f"Not enough stock for: {i['name']}")
            done.append((i["id"], i["qty"]))
        payment = {"gateway": "local", "transaction_id": None}
        if PAYMENT_URL:
            try:
                payment = self.charge(u, card, cart["total_cents"])
            except ApiError:
                for pid, qty in done:                     # give the stock back
                    mdb.products.update_one({"_id": pid}, {"$inc": {"stock": qty}})
                raise
        seq = mdb.counters.find_one_and_update({"_id": "orders"}, {"$inc": {"seq": 1}},
                                               upsert=True, return_document=ReturnDocument.AFTER)["seq"]
        order = {"_id": seq, "username": u["_id"], "total_cents": cart["total_cents"], "card_last4": card[-4:],
                 "status": "PAID", "served_by": HOSTNAME, "created": now(),
                 "payment_gateway": payment.get("gateway"), "payment_txn": payment.get("transaction_id"),
                 "items": [{"product_id": i["id"], "name": i["name"], "qty": i["qty"],
                            "price_cents": i["price_cents"]} for i in cart["items"]]}
        mdb.orders.insert_one(order)
        mdb.stock_log.insert_many([{"sku": i["sku"], "delta": -i["qty"], "reason": f"order #{seq}", "created": now()}
                                   for i in cart["items"]])
        mdb.carts.delete_one({"_id": u["_id"]})
        log(f"order #{seq} PAID by {u['_id']!r} total={cart['total_cents'] / 100:.2f} via {payment.get('gateway')}")
        METRICS.inc("orders")
        METRICS.inc("order_amount_cents", cart["total_cents"])
        order["id"] = order.pop("_id")
        return self.reply(order, 201)


def _charge(self, u, card, amount):
    """Ask the external payment gateway (Lab 10) to charge the card."""
    body = json.dumps({"card": card, "amount_cents": amount, "customer": u["_id"]}).encode()
    req = urllib.request.Request(PAYMENT_URL + "/charge", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            res = json.loads(e.read())
        except ValueError:
            res = {"approved": False, "reason": f"gateway HTTP {e.code}"}
        if e.code >= 500:
            METRICS.inc("payment_errors")
            raise ApiError(503, f"Payment gateway error: {res.get('reason', e.code)}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        METRICS.inc("payment_errors")
        log(f"payment gateway {PAYMENT_URL} unreachable: {e}")
        raise ApiError(503, f"Payment gateway unreachable ({PAYMENT_URL})")
    if not res.get("approved"):
        METRICS.inc("payment_declined")
        log(f"payment DECLINED by {res.get('gateway', PAYMENT_URL)} for {u['_id']!r}: {res.get('reason')}")
        raise ApiError(402, f"Payment declined: {res.get('reason', 'unknown reason')}")
    return res


Handler.charge = _charge


def main():
    signal.signal(signal.SIGTERM, lambda *_: (log("SIGTERM received, shutting down"), sys.exit(0)))
    log(f"ShopStore backend v{APP_VERSION} (Python {platform.python_version()}, pymongo {pymongo.version})")
    log(f"MONGO_URI={MONGO_URI}")
    log(f"PAYMENT_URL={PAYMENT_URL or '(local fake payments)'} FAULT_RATE={FAULT_RATE} FAULT_DELAY_MS={FAULT_DELAY_MS}")
    init_db()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log(f"listening on port {PORT}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
