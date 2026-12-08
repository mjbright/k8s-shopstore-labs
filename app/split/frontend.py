#!/usr/bin/env python3
"""
ShopStore FRONTEND - renders the web pages, holds NO data: every action is a call to the
backend REST API (backend.py). Used from Lab 7.5 onwards (namespace shopstore-fe).
Python standard library only. Stateless -> scale it freely (HPA in Lab 8).

Environment:
  PORT          listening port                         (default 8080)
  BACKEND_URL   base URL of the backend API            (default http://localhost:8081)
  SHOP_NAME     name shown in the banner               (default ShopStore)
  BANNER_COLOR  CSS colour of the banner               (default #16a085)
  APP_VERSION   version string shown in the footer     (default 2.0)
  PROMOTIONS_FILE  JSON file written by the Promotion controller of Lab 14, re-read at
                every request (default /promotions/promotions.json; ignored if absent)
"""
import html
import json
import os
import platform
import signal
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8080"))
BACKEND_URL = os.environ.get("BACKEND_URL", "http://localhost:8081").rstrip("/")
SHOP_NAME = os.environ.get("SHOP_NAME", "ShopStore")
BANNER_COLOR = os.environ.get("BANNER_COLOR", "#16a085")
APP_VERSION = os.environ.get("APP_VERSION", "2.0")
PROMOTIONS_FILE = os.environ.get("PROMOTIONS_FILE", "/promotions/promotions.json")
LOW_STOCK = 3
HOSTNAME = socket.gethostname()
STARTED = time.time()

CATEGORIES = {"men": ["trousers", "underpants", "shoes", "socks"],
              "women": ["dresses", "skirts", "underwear", "shoes"]}
ICONS = {"trousers": "👖", "underpants": "🩲", "shoes": "👞", "socks": "🧦",
         "dresses": "👗", "skirts": "👚", "underwear": "🩱"}


def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} [{HOSTNAME}] {msg}", flush=True)


def esc(s):
    return html.escape(str(s))


def money(c):
    return f"€{c / 100:,.2f}"


def promotions():
    """Active promotions published by the Lab 14 controller (a ConfigMap mounted as a file).
    Format: {"promotions": [{"name", "title", "discountPercent", "gender", "category", "endDate"}]}"""
    try:
        with open(PROMOTIONS_FILE, encoding="utf-8") as f:
            return json.load(f).get("promotions", [])
    except (OSError, ValueError):
        return []


def promo_for(product, promos):
    best = None
    for pr in promos:
        if pr.get("gender") and pr["gender"] != product["gender"]:
            continue
        if pr.get("category") and pr["category"] != product["category"]:
            continue
        if not best or pr.get("discountPercent", 0) > best.get("discountPercent", 0):
            best = pr
    return best


class BackendError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


def call(method, path, token=None, body=None, timeout=5):
    """Call the backend. Returns (json, served_by)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BACKEND_URL + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Session-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null"), r.headers.get("X-Served-By", "?")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", str(e))
        except ValueError:
            msg = str(e)
        raise BackendError(e.code, msg)
    except (urllib.error.URLError, OSError) as e:
        raise BackendError(503, f"backend unreachable at {BACKEND_URL}: {getattr(e, 'reason', e)}")


CSS = """
body{font-family:system-ui,Arial,sans-serif;margin:0;background:#f5f5f5;color:#222}
header{background:BANNER;color:#fff;padding:12px 24px;display:flex;align-items:center;gap:24px}
header a{color:#fff;text-decoration:none;font-weight:600}header .brand{font-size:1.4em}
header .right{margin-left:auto;display:flex;gap:16px;align-items:center}
main{max-width:1000px;margin:24px auto;padding:0 16px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:16px}
.card{background:#fff;border-radius:8px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.1)}
.icon{font-size:3em}.price{font-weight:700;color:#1a7f37}
.low{color:#b35900;font-weight:600}.out{color:#c00;font-weight:600}
table{border-collapse:collapse;width:100%;background:#fff}td,th{padding:8px;border-bottom:1px solid #ddd;text-align:left}
button,input[type=submit]{background:BANNER;color:#fff;border:0;padding:6px 14px;border-radius:4px;cursor:pointer}
input{padding:6px;margin:4px 0}
.flash{background:#fff3cd;border:1px solid #e0c46c;padding:10px;border-radius:4px;margin-bottom:16px}
.err{background:#f8d7da;border-color:#e09aa2}
footer{max-width:1000px;margin:32px auto;padding:8px 16px;color:#777;font-size:.85em;border-top:1px solid #ddd}
code{background:#eee;padding:1px 4px;border-radius:3px}
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ShopStore-FE/" + APP_VERSION

    def log_message(self, fmt, *args):
        if self.path not in ("/healthz", "/readyz"):
            log(f"{self.client_address[0]} {fmt % args}")

    # ---- plumbing ------------------------------------------------------------------
    def token(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        return c["session"].value if "session" in c else None

    def api(self, method, path, body=None):
        data, served_by = call(method, path, self.token(), body)
        self.be_hosts.add(served_by)
        return data

    def send(self, body, status=200, ctype="text/html; charset=utf-8"):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location, cookie=None):
        self.send_response(303)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def msg(self, path, text, err=False):
        sep = "&" if "?" in path else "?"
        return self.redirect(f"{path}{sep}{'err=1&' if err else ''}msg={urllib.parse.quote(text)}")

    def form(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode()).items()}

    def page(self, title, body, status=200):
        u = self.me
        cart_count = 0
        if u:
            try:
                cart_count = sum(i["qty"] for i in self.api("GET", "/api/cart")["items"])
            except BackendError:
                pass
        nav = (f'<span>👤 {esc(u["username"])}</span>' + ('<a href="/admin/stock">Stock</a>' if u["is_admin"] else "")
               + '<a href="/orders">Orders</a><form method="post" action="/logout" style="margin:0"><button>Logout</button></form>'
               if u else '<a href="/login">Login</a><a href="/register">Register</a>')
        fl = f'<div class="flash{" err" if self.q.get("err") else ""}">{esc(self.q["msg"])}</div>' if self.q.get("msg") else ""
        for pr in self.promos:
            scope = " ".join(x for x in (pr.get("gender"), pr.get("category")) if x) or "everything"
            fl = (f'<div class="flash" style="background:#fde2e4;border-color:#f08a96">🏷️ <b>{esc(pr.get("title") or pr["name"])}</b>'
                  f' - {pr.get("discountPercent")}% off {esc(scope)}'
                  f'{" until " + esc(pr["endDate"]) if pr.get("endDate") else ""}</div>') + fl
        self.send(f"""<!doctype html><html><head><meta charset="utf-8"><title>{esc(title)} - {esc(SHOP_NAME)}</title>
<style>{CSS.replace("BANNER", BANNER_COLOR)}</style></head><body>
<header><a class="brand" href="/">🛍️ {esc(SHOP_NAME)}</a><a href="/shop/men">Men</a><a href="/shop/women">Women</a>
<div class="right"><a href="/cart">🛒 Cart ({cart_count})</a>{nav}</div></header><main>{fl}{body}</main>
<footer>Frontend <b>{esc(HOSTNAME)}</b> · Backend <b>{esc(", ".join(sorted(self.be_hosts)) or "-")}</b>
 · ShopStore v{esc(APP_VERSION)} (3-tier) · Python {platform.python_version()} · <a href="/info">/info</a></footer>
</body></html>""", status)

    def card(self, p):
        s = p["stock"]
        st = ('<span class="out">Out of stock</span>' if s <= 0 else
              f'<span class="low">Only {s} left!</span>' if s <= LOW_STOCK else f"{s} in stock")
        pr = promo_for(p, self.promos)
        price = (f'<s>{money(p["price_cents"])}</s> {money(p["price_cents"] * (100 - pr["discountPercent"]) // 100)}'
                 f' <span class="low">-{pr["discountPercent"]}%</span>' if pr else money(p["price_cents"]))
        return f"""<div class="card"><div class="icon">{ICONS.get(p["category"], "👕")}</div>
<h3><a href="/product/{p["id"]}">{esc(p["name"])}</a></h3><div class="price">{price}</div><div>{st}</div>
<form method="post" action="/cart/add"><input type="hidden" name="product_id" value="{p["id"]}">
<input type="number" name="qty" value="1" min="1" style="width:50px"><button {"disabled" if s <= 0 else ""}>Add to cart</button></form></div>"""

    # ---- routing -------------------------------------------------------------------
    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        self.q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        self.be_hosts = set()
        self.promos = promotions()
        parts = [p for p in url.path.split("/") if p]
        if url.path == "/healthz":
            return self.send("ok\n", ctype="text/plain")
        if url.path == "/burn":   # CPU load generator for the HPA exercise (Lab 8.3)
            ms = min(int(self.q.get("ms", "100")), 5000)
            end, n = time.time() + ms / 1000, 0
            while time.time() < end:
                n += 1
            return self.send(f"burned {ms}ms of CPU on {HOSTNAME} ({n} loops)\n", ctype="text/plain")
        try:
            if url.path == "/readyz":
                self.api("GET", "/readyz")
                return self.send("ready\n", ctype="text/plain")
            if url.path == "/info":
                be = self.api("GET", "/info")
                return self.send(json.dumps({"frontend": {"hostname": HOSTNAME, "app_version": APP_VERSION,
                                             "python": platform.python_version(), "backend_url": BACKEND_URL,
                                             "uptime_seconds": int(time.time() - STARTED)}, "backend": be},
                                            indent=2) + "\n", ctype="application/json")
            self.me = None
            if self.token():
                try:
                    self.me = self.api("GET", "/api/me")
                except BackendError as e:
                    if e.status != 401:
                        raise
            if url.path == "/":
                return self.home()
            if parts and parts[0] == "shop" and len(parts) in (2, 3) and parts[1] in CATEGORIES:
                return self.shop(parts[1], parts[2] if len(parts) == 3 else None)
            if len(parts) == 2 and parts[0] == "product" and parts[1].isdigit():
                return self.product(int(parts[1]))
            if url.path in ("/login", "/register"):
                return self.login_form(url.path[1:])
            if url.path == "/cart":
                return self.cart()
            if url.path == "/checkout":
                return self.checkout_form()
            if url.path == "/orders":
                return self.orders()
            if url.path == "/admin/stock":
                return self.admin_stock()
            return self.page("Not found", "<h1>404 - Not found</h1>", 404)
        except BackendError as e:
            log(f"backend error {e.status}: {e.msg}")
            self.send(f"<h1>Backend error {e.status}</h1><p>{esc(e.msg)}</p><p>Frontend: {esc(HOSTNAME)}</p>",
                      502 if e.status >= 500 else e.status)

    def do_POST(self):
        self.be_hosts = set()
        p = urllib.parse.urlparse(self.path).path
        f = self.form()
        try:
            if p in ("/login", "/register"):
                r = self.api("POST", "/api/" + p[1:], {"username": f.get("username", ""), "password": f.get("password", "")})
                self.send_response(303)
                self.send_header("Location", "/?msg=" + urllib.parse.quote(f"Welcome {r['username']}"))
                self.send_header("Set-Cookie", f"session={r['token']}; Path=/; HttpOnly; SameSite=Lax")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            if p == "/logout":
                if self.token():
                    self.api("POST", "/api/logout")
                return self.redirect("/?msg=Logged+out", "session=; Path=/; Max-Age=0")
            if not self.token():
                return self.msg("/login", "Please log in first", True)
            if p == "/cart/add":
                self.api("POST", "/api/cart", {"product_id": int(f["product_id"]), "qty": int(f.get("qty", 1) or 1), "mode": "add"})
                return self.msg(f"/product/{int(f['product_id'])}", "Added to your cart")
            if p == "/cart/update":
                self.api("POST", "/api/cart", {"product_id": int(f["product_id"]), "qty": int(f.get("qty", 0) or 0), "mode": "set"})
                return self.msg("/cart", "Cart updated")
            if p == "/checkout":
                o = self.api("POST", "/api/checkout", {k: f.get(k, "") for k in ("holder", "card", "expiry", "cvv")})
                return self.msg("/orders", f"Thank you! Order #{o['id']} is paid.")
            if p == "/admin/stock":
                self.api("POST", "/api/admin/stock", {"product_id": int(f["product_id"]), "delta": int(f.get("delta", 0) or 0)})
                return self.msg("/admin/stock", "Stock updated")
            return self.send("Not found", 404)
        except BackendError as e:
            back = {"/login": "/login", "/register": "/register", "/checkout": "/checkout"}.get(p, "/cart")
            if e.status == 401 and p not in ("/login", "/register"):
                back = "/login"
            return self.msg(back, e.msg, True)

    # ---- pages ---------------------------------------------------------------------
    def home(self):
        low = self.api("GET", "/api/products?low=4")
        tiles = "".join(f'<div class="card"><h2><a href="/shop/{g}">{g.title()}</a></h2>'
                        + "<br>".join(f'<a href="/shop/{g}/{c}">{ICONS.get(c, "")} {c.title()}</a>' for c in cats)
                        + "</div>" for g, cats in CATEGORIES.items())
        who = f", {esc(self.me['username'])}" if self.me else ""
        self.page("Home", f'<h1>Welcome{who}!</h1><div class="grid">{tiles}</div><h2>Hurry - almost gone</h2>'
                          f'<div class="grid">{"".join(self.card(p) for p in low)}</div>')

    def shop(self, gender, category):
        if category and category not in CATEGORIES[gender]:
            return self.page("Not found", "<h1>Unknown category</h1>", 404)
        qs = f"gender={gender}" + (f"&category={category}" if category else "")
        rows = self.api("GET", "/api/products?" + qs)
        links = " · ".join(f'<a href="/shop/{gender}/{c}">{c.title()}</a>' for c in CATEGORIES[gender])
        title = gender.title() + (f" / {category.title()}" if category else "")
        self.page(title, f'<h1>{esc(title)}</h1><p>{links}</p><div class="grid">{"".join(self.card(p) for p in rows)}</div>')

    def product(self, pid):
        p = self.api("GET", f"/api/products/{pid}")
        self.page(p["name"], f'<p><a href="/shop/{p["gender"]}/{p["category"]}">← {p["gender"].title()} / {p["category"].title()}</a></p>'
                             f'<div class="grid">{self.card(p)}<div class="card"><h3>Details</h3><p>{esc(p["description"])}</p>'
                             f'<p>SKU: <code>{esc(p["sku"])}</code></p></div></div>')

    def login_form(self, mode):
        label = "Log in" if mode == "login" else "Create account"
        other = ('No account? <a href="/register">Register</a>' if mode == "login"
                 else 'Already registered? <a href="/login">Log in</a>')
        self.page(label, f"""<div class="card" style="max-width:360px"><h2>{label}</h2><form method="post" action="/{mode}">
Username<br><input name="username" required><br>Password<br><input name="password" type="password" required><br>
<input type="submit" value="{label}"></form><p>{other}</p></div>""")

    def cart(self):
        if not self.me:
            return self.msg("/login", "Please log in to see your cart", True)
        c = self.api("GET", "/api/cart")
        if not c["items"]:
            return self.page("Cart", "<h1>Your cart is empty</h1>")
        lines = "".join(
            f'<tr><td>{ICONS.get(r["category"], "")} {esc(r["name"])}</td><td>{money(r["price_cents"])}</td>'
            f'<td><form method="post" action="/cart/update" style="margin:0"><input type="hidden" name="product_id" value="{r["id"]}">'
            f'<input type="number" name="qty" value="{r["qty"]}" min="0" style="width:50px"><button>Update</button></form></td>'
            f'<td>{money(r["qty"] * r["price_cents"])}</td></tr>' for r in c["items"])
        self.page("Cart", f"<h1>Your cart</h1><table><tr><th>Product</th><th>Price</th><th>Qty (0 = remove)</th><th>Subtotal</th></tr>"
                          f"{lines}<tr><th colspan=3>Total</th><th>{money(c['total_cents'])}</th></tr></table>"
                          f'<p><a href="/checkout"><button>Proceed to checkout</button></a></p>')

    def checkout_form(self):
        if not self.me:
            return self.msg("/login", "Please log in first", True)
        total = self.api("GET", "/api/cart")["total_cents"]
        if not total:
            return self.redirect("/cart")
        self.page("Checkout", f"""<div class="card" style="max-width:420px"><h2>Payment - {money(total)}</h2>
<p><i>NOT a real payment. Any 16-digit number works, except <code>4000000000000002</code> (always declined).</i></p>
<form method="post" action="/checkout">Card holder<br><input name="holder" required><br>
Card number<br><input name="card" placeholder="4242 4242 4242 4242" required><br>
Expiry (MM/YY)<br><input name="expiry" placeholder="12/29" required><br>
CVV<br><input name="cvv" placeholder="123" required style="width:60px"><br><input type="submit" value="Pay {money(total)}"></form></div>""")

    def orders(self):
        if not self.me:
            return self.redirect("/login")
        orders = self.api("GET", "/api/orders")
        if not orders:
            return self.page("Orders", "<h1>No orders yet</h1>")
        out = "".join(
            f'<div class="card"><h3>Order #{o["id"]} - {esc(o["status"])} - {money(o["total_cents"])}</h3>'
            f'<p>{esc(o["created"])} UTC · card ****{esc(o["card_last4"])} · processed by backend <code>{esc(o["served_by"])}</code></p><ul>'
            + "".join(f"<li>{i['qty']} × {esc(i['name'])} @ {money(i['price_cents'])}</li>" for i in o["items"])
            + "</ul></div>" for o in orders)
        self.page("Orders", "<h1>Your orders</h1>" + out)

    def admin_stock(self):
        if not self.me or not self.me["is_admin"]:
            return self.page("Forbidden", "<h1>403 - admin only</h1>", 403)
        d = self.api("GET", "/api/admin/stock")
        rows = "".join(
            f'<tr><td>{esc(p["sku"])}</td><td>{esc(p["name"])}</td><td class="{"out" if p["stock"] <= 0 else "low" if p["stock"] <= LOW_STOCK else ""}">'
            f'{p["stock"]}</td><td><form method="post" action="/admin/stock" style="margin:0"><input type="hidden" name="product_id" '
            f'value="{p["id"]}"><input type="number" name="delta" value="10" style="width:60px"><button>Adjust</button></form></td></tr>'
            for p in d["products"])
        hist = "".join(f"<tr><td>{esc(r['created'])}</td><td>{esc(r['sku'])}</td><td>{r['delta']:+d}</td><td>{esc(r['reason'])}</td></tr>"
                       for r in d["log"])
        self.page("Stock", f"<h1>Stock control</h1><table><tr><th>SKU</th><th>Name</th><th>Stock</th><th>Adjust (+/-)</th></tr>{rows}</table>"
                           f"<h2>Recent stock movements</h2><table><tr><th>When (UTC)</th><th>SKU</th><th>Delta</th><th>Reason</th></tr>{hist}</table>")


def main():
    signal.signal(signal.SIGTERM, lambda *_: (log("SIGTERM received, shutting down"), sys.exit(0)))
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log(f"ShopStore frontend v{APP_VERSION} (Python {platform.python_version()}) on port {PORT}, backend={BACKEND_URL}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
