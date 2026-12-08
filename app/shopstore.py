#!/usr/bin/env python3
"""
ShopStore - a tiny *monolithic* clothing shop used throughout the Kubernetes labs.

Design goals
------------
* Python standard library ONLY  -> runs in an unmodified `python:3.x-slim` image,
  so in Lab 3 we can ship the code in a ConfigMap and never build an image.
* One file for the application  -> easy to read, easy to put in a ConfigMap.
* SQLite persistence            -> one file (DB_PATH) holds ALL state, which makes
  "where does my data live?" very visible when Pods are deleted.
* Kubernetes friendly           -> /healthz, /readyz, /info endpoints, logs to stdout,
  handles SIGTERM, shows the hostname (= Pod name) and Python version in every page.

Configuration (environment variables)
-------------------------------------
  PORT                 listening port                      (default 31000)
  DB_PATH              SQLite database file                (default ./data/shopstore.db)
  SHOP_NAME            name shown in the banner            (default ShopStore)
  BANNER_COLOR         CSS colour of the banner            (default #2c3e50)
  APP_VERSION          version string shown in the footer  (default 1.0)
  ADMIN_PASSWORD       password of the 'admin' account     (default admin) - only used at first start
  LOW_STOCK_THRESHOLD  stock level flagged as "low"        (default 3)
  ANNOUNCEMENT_FILE    text file shown as a banner on every page, RE-READ at each request
                       (Lab 9: mount it from a ConfigMap and edit it live)  (default: none)

Run it:   python3 shopstore.py          then browse to http://<host>:31000
"""

import contextlib
import hashlib
import hmac
import html
import json
import os
import platform
import secrets
import signal
import socket
import sqlite3
import sys
import time
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_VERSION = os.environ.get("APP_VERSION", "1.0")
PORT = int(os.environ.get("PORT", "31000"))
DB_PATH = os.environ.get("DB_PATH", os.path.join(os.getcwd(), "data", "shopstore.db"))
SHOP_NAME = os.environ.get("SHOP_NAME", "ShopStore")
BANNER_COLOR = os.environ.get("BANNER_COLOR", "#2c3e50")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin")
LOW_STOCK = int(os.environ.get("LOW_STOCK_THRESHOLD", "3"))
ANNOUNCEMENT_FILE = os.environ.get("ANNOUNCEMENT_FILE", "")
HOSTNAME = socket.gethostname()
STARTED = time.time()

# --------------------------------------------------------------------------------------
# Catalogue - seeded on first start only (the DB is the source of truth afterwards)
# --------------------------------------------------------------------------------------
CATEGORIES = {
    "men": ["trousers", "underpants", "shoes", "socks"],
    "women": ["dresses", "skirts", "underwear", "shoes"],
}
ICONS = {"trousers": "👖", "underpants": "🩲", "shoes": "👞", "socks": "🧦",
         "dresses": "👗", "skirts": "👚", "underwear": "🩱"}
SEED_PRODUCTS = [
    # sku, gender, category, name, price (cents), stock, description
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

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    pw_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT UNIQUE NOT NULL,
    gender TEXT NOT NULL,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    stock INTEGER NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cart_items (
    user_id INTEGER NOT NULL REFERENCES users(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty INTEGER NOT NULL,
    PRIMARY KEY (user_id, product_id)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    total_cents INTEGER NOT NULL,
    card_last4 TEXT NOT NULL,
    status TEXT NOT NULL,
    served_by TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS order_items (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    qty INTEGER NOT NULL,
    price_cents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


# --------------------------------------------------------------------------------------
# Database helpers
# --------------------------------------------------------------------------------------
@contextlib.contextmanager
def db():
    """Open a connection, commit on success / rollback on error, and always close it."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def hash_pw(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    fresh = not os.path.exists(DB_PATH)
    with db() as conn:
        conn.executescript(SCHEMA)
        if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO products (sku, gender, category, name, price_cents, stock, description) "
                "VALUES (?,?,?,?,?,?,?)", SEED_PRODUCTS)
            log(f"seeded {len(SEED_PRODUCTS)} products")
        if conn.execute("SELECT COUNT(*) FROM users WHERE username='admin'").fetchone()[0] == 0:
            salt = secrets.token_hex(8)
            conn.execute("INSERT INTO users (username, pw_hash, salt, is_admin) VALUES (?,?,?,1)",
                         ("admin", hash_pw(ADMIN_PASSWORD, salt), salt))
            log("created 'admin' user")
    log(f"database {'CREATED' if fresh else 'OPENED (existing data found)'}: {DB_PATH}")


def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} [{HOSTNAME}] {msg}", flush=True)


def money(cents):
    return f"€{cents / 100:,.2f}"


def esc(s):
    return html.escape(str(s))


# --------------------------------------------------------------------------------------
# HTML rendering
# --------------------------------------------------------------------------------------
CSS = """
body{font-family:system-ui,Arial,sans-serif;margin:0;background:#f5f5f5;color:#222}
header{background:BANNER;color:#fff;padding:12px 24px;display:flex;align-items:center;gap:24px}
header a{color:#fff;text-decoration:none;font-weight:600}
header .brand{font-size:1.4em}
header .right{margin-left:auto;display:flex;gap:16px;align-items:center}
main{max-width:1000px;margin:24px auto;padding:0 16px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:16px}
.card{background:#fff;border-radius:8px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.1)}
.icon{font-size:3em}
.price{font-weight:700;color:#1a7f37}
.low{color:#b35900;font-weight:600}.out{color:#c00;font-weight:600}
table{border-collapse:collapse;width:100%;background:#fff}
td,th{padding:8px;border-bottom:1px solid #ddd;text-align:left}
button,input[type=submit]{background:BANNER;color:#fff;border:0;padding:6px 14px;border-radius:4px;cursor:pointer}
input{padding:6px;margin:4px 0}
.flash{background:#fff3cd;border:1px solid #e0c46c;padding:10px;border-radius:4px;margin-bottom:16px}
.err{background:#f8d7da;border-color:#e09aa2}
footer{max-width:1000px;margin:32px auto;padding:8px 16px;color:#777;font-size:.85em;border-top:1px solid #ddd}
code{background:#eee;padding:1px 4px;border-radius:3px}
"""


def page(title, body, user=None, flash=None, error=False, cart_count=0):
    nav_user = (f'<span>👤 {esc(user["username"])}</span>'
                + ('<a href="/admin/stock">Stock</a>' if user["is_admin"] else "")
                + '<a href="/orders">Orders</a>'
                + '<form method="post" action="/logout" style="margin:0"><button>Logout</button></form>'
                if user else '<a href="/login">Login</a><a href="/register">Register</a>')
    fl = f'<div class="flash{" err" if error else ""}">{esc(flash)}</div>' if flash else ""
    ann = announcement()
    if ann:
        fl = f'<div class="flash" style="background:#d1ecf1;border-color:#86cfda">📣 {esc(ann)}</div>' + fl
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{esc(title)} - {esc(SHOP_NAME)}</title>
<style>{CSS.replace("BANNER", BANNER_COLOR)}</style></head><body>
<header><a class="brand" href="/">🛍️ {esc(SHOP_NAME)}</a><a href="/shop/men">Men</a><a href="/shop/women">Women</a>
<div class="right"><a href="/cart">🛒 Cart ({cart_count})</a>{nav_user}</div></header>
<main>{fl}{body}</main>
<footer>Served by <b>{esc(HOSTNAME)}</b> · ShopStore v{esc(APP_VERSION)} · Python {platform.python_version()}
 · DB <code>{esc(DB_PATH)}</code> · up {int(time.time() - STARTED)}s · <a href="/info">/info</a></footer>
</body></html>"""


def announcement():
    """Content of ANNOUNCEMENT_FILE (read at every request, so a ConfigMap update shows up live)."""
    if not ANNOUNCEMENT_FILE:
        return ""
    try:
        with open(ANNOUNCEMENT_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def product_card(p):
    stock = p["stock"]
    if stock <= 0:
        s = '<span class="out">Out of stock</span>'
    elif stock <= LOW_STOCK:
        s = f'<span class="low">Only {stock} left!</span>'
    else:
        s = f"{stock} in stock"
    return f"""<div class="card"><div class="icon">{ICONS.get(p["category"], "👕")}</div>
<h3><a href="/product/{p["id"]}">{esc(p["name"])}</a></h3>
<div class="price">{money(p["price_cents"])}</div><div>{s}</div>
<form method="post" action="/cart/add"><input type="hidden" name="product_id" value="{p["id"]}">
<input type="number" name="qty" value="1" min="1" style="width:50px">
<button {"disabled" if stock <= 0 else ""}>Add to cart</button></form></div>"""


# --------------------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "ShopStore/" + APP_VERSION

    # ---- plumbing ------------------------------------------------------------------
    def log_message(self, fmt, *args):
        if self.path not in ("/healthz", "/readyz"):   # keep probe noise out of the logs
            log(f"{self.client_address[0]} {fmt % args}")

    def send(self, body, status=200, ctype="text/html; charset=utf-8", headers=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location, cookie=None):
        self.send_response(303)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def form(self):
        length = int(self.headers.get("Content-Length", 0))
        data = self.rfile.read(length).decode()
        return {k: v[0] for k, v in urllib.parse.parse_qs(data).items()}

    def current_user(self, conn):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        if "session" not in c:
            return None
        return conn.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
                            (c["session"].value,)).fetchone()

    def cart_count(self, conn, user):
        if not user:
            return 0
        return conn.execute("SELECT COALESCE(SUM(qty),0) FROM cart_items WHERE user_id=?",
                            (user["id"],)).fetchone()[0]

    def render(self, conn, user, title, body, flash=None, error=False, status=200):
        self.send(page(title, body, user, flash, error, self.cart_count(conn, user)), status)

    # ---- routing -------------------------------------------------------------------
    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        parts = [p for p in url.path.split("/") if p]
        try:
            # --- endpoints that do not need the database --------------------------
            if url.path == "/healthz":
                return self.send("ok\n", ctype="text/plain")
            if url.path == "/burn":                    # CPU load generator (used for HPA in Lab 8)
                ms = min(int(q.get("ms", "100")), 5000)
                end, n = time.time() + ms / 1000, 0
                while time.time() < end:
                    n += 1
                return self.send(f"burned {ms}ms of CPU on {HOSTNAME} ({n} loops)\n", ctype="text/plain")
            with db() as conn:
                user = self.current_user(conn)
                flash = q.get("msg")
                error = q.get("err") == "1"
                if url.path == "/readyz":
                    conn.execute("SELECT 1 FROM products LIMIT 1").fetchone()
                    return self.send("ready\n", ctype="text/plain")
                if url.path == "/info":
                    return self.send(json.dumps(self.info(conn), indent=2) + "\n", ctype="application/json")
                if url.path == "/api/products":
                    rows = [dict(r) for r in conn.execute("SELECT * FROM products ORDER BY id")]
                    return self.send(json.dumps(rows, indent=2) + "\n", ctype="application/json")
                if url.path == "/":
                    return self.home(conn, user, flash, error)
                if parts and parts[0] == "shop" and len(parts) in (2, 3) and parts[1] in CATEGORIES:
                    return self.shop(conn, user, parts[1], parts[2] if len(parts) == 3 else None)
                if len(parts) == 2 and parts[0] == "product" and parts[1].isdigit():
                    return self.product(conn, user, int(parts[1]), flash, error)
                if url.path == "/login":
                    return self.login_form(conn, user, "login", flash, error)
                if url.path == "/register":
                    return self.login_form(conn, user, "register", flash, error)
                if url.path == "/cart":
                    return self.cart(conn, user, flash, error)
                if url.path == "/checkout":
                    return self.checkout_form(conn, user, flash, error)
                if url.path == "/orders":
                    return self.orders(conn, user, flash, error)
                if url.path == "/admin/stock":
                    return self.admin_stock(conn, user, flash, error)
                return self.render(conn, user, "Not found", "<h1>404 - Not found</h1>", status=404)
        except Exception as e:  # show errors instead of hanging the browser
            log(f"ERROR {e!r}")
            self.send(f"<h1>500 Internal error</h1><pre>{esc(e)}</pre>", 500)

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        f = self.form()
        try:
            with db() as conn:
                user = self.current_user(conn)
                if url.path == "/login":
                    return self.do_login(conn, f)
                if url.path == "/register":
                    return self.do_register(conn, f)
                if url.path == "/logout":
                    conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],)) if user else None
                    return self.redirect("/?msg=Logged+out", "session=; Path=/; Max-Age=0")
                if not user:
                    return self.redirect("/login?err=1&msg=" + urllib.parse.quote("Please log in first"))
                if url.path == "/cart/add":
                    return self.cart_add(conn, user, f)
                if url.path == "/cart/update":
                    return self.cart_update(conn, user, f)
                if url.path == "/checkout":
                    return self.do_checkout(conn, user, f)
                if url.path == "/admin/stock":
                    return self.do_admin_stock(conn, user, f)
                return self.send("Not found", 404)
        except Exception as e:
            log(f"ERROR {e!r}")
            self.send(f"<h1>500 Internal error</h1><pre>{esc(e)}</pre>", 500)

    # ---- pages ---------------------------------------------------------------------
    def info(self, conn):
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("users", "products", "cart_items", "orders")}
        return {"hostname": HOSTNAME, "app_version": APP_VERSION, "python": platform.python_version(),
                "db_path": DB_PATH, "db_size_bytes": os.path.getsize(DB_PATH),
                "uptime_seconds": int(time.time() - STARTED), "pid": os.getpid(), "counts": counts}

    def home(self, conn, user, flash, error):
        low = conn.execute("SELECT * FROM products WHERE stock>0 ORDER BY stock LIMIT 4").fetchall()
        tiles = "".join(
            f'<div class="card"><h2><a href="/shop/{g}">{g.title()}</a></h2>'
            + "<br>".join(f'<a href="/shop/{g}/{c}">{ICONS.get(c, "")} {c.title()}</a>' for c in cats)
            + "</div>" for g, cats in CATEGORIES.items())
        body = (f"<h1>Welcome{', ' + esc(user['username']) if user else ''}!</h1>"
                f'<div class="grid">{tiles}</div><h2>Hurry - almost gone</h2>'
                f'<div class="grid">{"".join(product_card(p) for p in low)}</div>')
        self.render(conn, user, "Home", body, flash, error)

    def shop(self, conn, user, gender, category):
        if category and category not in CATEGORIES[gender]:
            return self.render(conn, user, "Not found", "<h1>Unknown category</h1>", status=404)
        sql, args = "SELECT * FROM products WHERE gender=?", [gender]
        if category:
            sql += " AND category=?"
            args.append(category)
        rows = conn.execute(sql + " ORDER BY category, name", args).fetchall()
        links = " · ".join(f'<a href="/shop/{gender}/{c}">{c.title()}</a>' for c in CATEGORIES[gender])
        title = f"{gender.title()}{' / ' + category.title() if category else ''}"
        body = f'<h1>{esc(title)}</h1><p>{links}</p><div class="grid">{"".join(product_card(p) for p in rows)}</div>'
        self.render(conn, user, title, body)

    def product(self, conn, user, pid, flash, error):
        p = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
        if not p:
            return self.render(conn, user, "Not found", "<h1>No such product</h1>", status=404)
        body = (f'<p><a href="/shop/{p["gender"]}/{p["category"]}">← {p["gender"].title()} / '
                f'{p["category"].title()}</a></p><div class="grid">{product_card(p)}'
                f'<div class="card"><h3>Details</h3><p>{esc(p["description"])}</p><p>SKU: <code>{esc(p["sku"])}</code></p></div></div>')
        self.render(conn, user, p["name"], body, flash, error)

    def login_form(self, conn, user, mode, flash, error):
        label = "Log in" if mode == "login" else "Create account"
        other = ('No account? <a href="/register">Register</a>' if mode == "login"
                 else 'Already registered? <a href="/login">Log in</a>')
        body = f"""<div class="card" style="max-width:360px"><h2>{label}</h2>
<form method="post" action="/{mode}">Username<br><input name="username" required><br>
Password<br><input name="password" type="password" required><br><input type="submit" value="{label}"></form>
<p>{other}</p></div>"""
        self.render(conn, user, label, body, flash, error)

    def cart(self, conn, user, flash, error):
        if not user:
            return self.redirect("/login?err=1&msg=" + urllib.parse.quote("Please log in to see your cart"))
        rows = conn.execute("SELECT p.*, c.qty FROM cart_items c JOIN products p ON p.id=c.product_id "
                            "WHERE c.user_id=? ORDER BY p.name", (user["id"],)).fetchall()
        if not rows:
            return self.render(conn, user, "Cart", "<h1>Your cart is empty</h1>", flash, error)
        total = sum(r["qty"] * r["price_cents"] for r in rows)
        lines = "".join(
            f'<tr><td>{ICONS.get(r["category"], "")} {esc(r["name"])}</td><td>{money(r["price_cents"])}</td>'
            f'<td><form method="post" action="/cart/update" style="margin:0"><input type="hidden" name="product_id" '
            f'value="{r["id"]}"><input type="number" name="qty" value="{r["qty"]}" min="0" style="width:50px">'
            f'<button>Update</button></form></td><td>{money(r["qty"] * r["price_cents"])}</td>'
            f'<td>{"" if r["qty"] <= r["stock"] else "<span class=out>only " + str(r["stock"]) + " in stock</span>"}</td></tr>'
            for r in rows)
        body = (f"<h1>Your cart</h1><table><tr><th>Product</th><th>Price</th><th>Qty (0 = remove)</th>"
                f"<th>Subtotal</th><th></th></tr>{lines}<tr><th colspan=3>Total</th><th>{money(total)}</th><th></th></tr>"
                f'</table><p><a href="/checkout"><button>Proceed to checkout</button></a></p>')
        self.render(conn, user, "Cart", body, flash, error)

    def checkout_form(self, conn, user, flash, error):
        if not user:
            return self.redirect("/login?err=1&msg=" + urllib.parse.quote("Please log in first"))
        total = conn.execute("SELECT COALESCE(SUM(c.qty*p.price_cents),0) FROM cart_items c JOIN products p "
                             "ON p.id=c.product_id WHERE c.user_id=?", (user["id"],)).fetchone()[0]
        if total == 0:
            return self.redirect("/cart")
        body = f"""<div class="card" style="max-width:420px"><h2>Payment - {money(total)}</h2>
<p><i>This is NOT a real payment. Any 16-digit number works,
except <code>4000000000000002</code> which is always declined.</i></p>
<form method="post" action="/checkout">Card holder<br><input name="holder" required><br>
Card number<br><input name="card" placeholder="4242 4242 4242 4242" required><br>
Expiry (MM/YY)<br><input name="expiry" placeholder="12/29" required><br>
CVV<br><input name="cvv" placeholder="123" required style="width:60px"><br>
<input type="submit" value="Pay {money(total)}"></form></div>"""
        self.render(conn, user, "Checkout", body, flash, error)

    def orders(self, conn, user, flash, error):
        if not user:
            return self.redirect("/login")
        orders = conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC", (user["id"],)).fetchall()
        if not orders:
            return self.render(conn, user, "Orders", "<h1>No orders yet</h1>", flash, error)
        out = []
        for o in orders:
            items = conn.execute("SELECT * FROM order_items WHERE order_id=?", (o["id"],)).fetchall()
            li = "".join(f"<li>{i['qty']} × {esc(i['name'])} @ {money(i['price_cents'])}</li>" for i in items)
            out.append(f'<div class="card"><h3>Order #{o["id"]} - {esc(o["status"])} - {money(o["total_cents"])}</h3>'
                       f'<p>{esc(o["created"])} UTC · card ****{esc(o["card_last4"])} · processed by '
                       f'<code>{esc(o["served_by"])}</code></p><ul>{li}</ul></div>')
        self.render(conn, user, "Orders", "<h1>Your orders</h1>" + "".join(out), flash, error)

    def admin_stock(self, conn, user, flash, error):
        if not user or not user["is_admin"]:
            return self.render(conn, user, "Forbidden", "<h1>403 - admin only</h1>", status=403)
        rows = conn.execute("SELECT * FROM products ORDER BY gender, category, name").fetchall()
        lines = "".join(
            f'<tr><td>{esc(p["sku"])}</td><td>{esc(p["name"])}</td><td class="{"out" if p["stock"] <= 0 else "low" if p["stock"] <= LOW_STOCK else ""}">'
            f'{p["stock"]}</td><td><form method="post" action="/admin/stock" style="margin:0">'
            f'<input type="hidden" name="product_id" value="{p["id"]}"><input type="number" name="delta" value="10" '
            f'style="width:60px"><button>Adjust</button></form></td></tr>' for p in rows)
        log_rows = conn.execute("SELECT l.*, p.sku FROM stock_log l JOIN products p ON p.id=l.product_id "
                                "ORDER BY l.id DESC LIMIT 15").fetchall()
        hist = "".join(f"<tr><td>{esc(r['created'])}</td><td>{esc(r['sku'])}</td><td>{r['delta']:+d}</td>"
                       f"<td>{esc(r['reason'])}</td></tr>" for r in log_rows)
        body = (f"<h1>Stock control</h1><p>Low-stock threshold: {LOW_STOCK}</p><table><tr><th>SKU</th><th>Name</th>"
                f"<th>Stock</th><th>Adjust (+/-)</th></tr>{lines}</table><h2>Recent stock movements</h2>"
                f"<table><tr><th>When (UTC)</th><th>SKU</th><th>Delta</th><th>Reason</th></tr>{hist}</table>")
        self.render(conn, user, "Stock", body, flash, error)

    # ---- actions -------------------------------------------------------------------
    def do_login(self, conn, f):
        u = conn.execute("SELECT * FROM users WHERE username=?", (f.get("username", ""),)).fetchone()
        if not u or not hmac.compare_digest(u["pw_hash"], hash_pw(f.get("password", ""), u["salt"])):
            log(f"failed login for {f.get('username', '')!r}")
            return self.redirect("/login?err=1&msg=" + urllib.parse.quote("Invalid username or password"))
        token = secrets.token_hex(16)
        conn.execute("INSERT INTO sessions (token, user_id) VALUES (?,?)", (token, u["id"]))
        log(f"user {u['username']!r} logged in")
        self.redirect("/?msg=" + urllib.parse.quote(f"Welcome back {u['username']}"),
                      f"session={token}; Path=/; HttpOnly; SameSite=Lax")

    def do_register(self, conn, f):
        name, pw = f.get("username", "").strip(), f.get("password", "")
        if not name.isalnum() or len(name) > 30 or len(pw) < 3:
            return self.redirect("/register?err=1&msg=" + urllib.parse.quote(
                "Username must be alphanumeric (max 30), password at least 3 characters"))
        salt = secrets.token_hex(8)
        try:
            conn.execute("INSERT INTO users (username, pw_hash, salt) VALUES (?,?,?)", (name, hash_pw(pw, salt), salt))
        except sqlite3.IntegrityError:
            return self.redirect("/register?err=1&msg=" + urllib.parse.quote("That username is taken"))
        log(f"new user {name!r} registered")
        self.do_login(conn, f)

    def cart_add(self, conn, user, f):
        pid, qty = int(f.get("product_id", 0)), max(1, int(f.get("qty", 1) or 1))
        p = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
        if not p:
            return self.redirect("/?err=1&msg=No+such+product")
        conn.execute("INSERT INTO cart_items (user_id, product_id, qty) VALUES (?,?,?) "
                     "ON CONFLICT(user_id, product_id) DO UPDATE SET qty = qty + excluded.qty",
                     (user["id"], pid, qty))
        self.redirect(f"/product/{pid}?msg=" + urllib.parse.quote(f"Added {qty} × {p['name']} to your cart"))

    def cart_update(self, conn, user, f):
        pid, qty = int(f.get("product_id", 0)), int(f.get("qty", 0) or 0)
        if qty <= 0:
            conn.execute("DELETE FROM cart_items WHERE user_id=? AND product_id=?", (user["id"], pid))
        else:
            conn.execute("UPDATE cart_items SET qty=? WHERE user_id=? AND product_id=?", (qty, user["id"], pid))
        self.redirect("/cart?msg=Cart+updated")

    def do_checkout(self, conn, user, f):
        card = "".join(ch for ch in f.get("card", "") if ch.isdigit())
        bad = lambda m: self.redirect("/checkout?err=1&msg=" + urllib.parse.quote(m))
        if len(card) != 16:
            return bad("Card number must have 16 digits")
        if not (len(f.get("cvv", "")) == 3 and f.get("cvv", "").isdigit()):
            return bad("CVV must be 3 digits")
        if card == "4000000000000002":
            log(f"payment DECLINED for {user['username']!r}")
            return bad("Payment declined by the (fake) bank")
        conn.execute("BEGIN IMMEDIATE")      # lock: stock check + decrement must be atomic
        items = conn.execute("SELECT p.*, c.qty FROM cart_items c JOIN products p ON p.id=c.product_id "
                             "WHERE c.user_id=?", (user["id"],)).fetchall()
        if not items:
            conn.rollback()
            return self.redirect("/cart")
        short = [i["name"] for i in items if i["qty"] > i["stock"]]
        if short:
            conn.rollback()
            return self.redirect("/cart?err=1&msg=" + urllib.parse.quote("Not enough stock for: " + ", ".join(short)))
        total = sum(i["qty"] * i["price_cents"] for i in items)
        cur = conn.execute("INSERT INTO orders (user_id, total_cents, card_last4, status, served_by) "
                           "VALUES (?,?,?,?,?)", (user["id"], total, card[-4:], "PAID", HOSTNAME))
        oid = cur.lastrowid
        for i in items:
            conn.execute("INSERT INTO order_items VALUES (?,?,?,?,?)", (oid, i["id"], i["name"], i["qty"], i["price_cents"]))
            conn.execute("UPDATE products SET stock = stock - ? WHERE id=?", (i["qty"], i["id"]))
            conn.execute("INSERT INTO stock_log (product_id, delta, reason) VALUES (?,?,?)",
                         (i["id"], -i["qty"], f"order #{oid}"))
        conn.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        conn.commit()
        log(f"order #{oid} PAID by {user['username']!r} total={money(total)}")
        self.redirect("/orders?msg=" + urllib.parse.quote(f"Thank you! Order #{oid} is paid."))

    def do_admin_stock(self, conn, user, f):
        if not user["is_admin"]:
            return self.send("Forbidden", 403)
        pid, delta = int(f.get("product_id", 0)), int(f.get("delta", 0) or 0)
        conn.execute("UPDATE products SET stock = MAX(0, stock + ?) WHERE id=?", (delta, pid))
        conn.execute("INSERT INTO stock_log (product_id, delta, reason) VALUES (?,?,?)",
                     (pid, delta, f"manual adjustment by {user['username']}"))
        log(f"stock of product {pid} adjusted by {delta:+d}")
        self.redirect("/admin/stock?msg=Stock+updated")


def main():
    # PID 1 in a container ignores SIGTERM unless a handler is installed -> without this,
    # `kubectl delete pod` would wait the full 30s terminationGracePeriodSeconds.
    signal.signal(signal.SIGTERM, lambda *_: (log("SIGTERM received, shutting down"), sys.exit(0)))
    init_db()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log(f"{SHOP_NAME} v{APP_VERSION} (Python {platform.python_version()}) listening on port {PORT}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("interrupted, shutting down")


if __name__ == "__main__":
    main()
