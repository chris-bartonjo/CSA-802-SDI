"""Online shop backend (port 5090). FastAPI with SQLite.

What it does
  * Shop API. Products, checkout, and a live status stream for each order (server-sent events).
  * Payment integration. Creates a payment at the gateway with the secret API key and an idempotency key.
    Receives the signed webhook, checks the signature with Stripe's library and ignores repeated events.
  * Outbox. A paid order and its OrderPaid event are saved in one transaction. A relay thread then publishes
    the event to the SNS topic and retries with backoff if AWS cannot be reached, so no paid order is lost.
  * OAuth 2.0 token endpoint (client credentials) and scope checks for the worker, dashboard and finance APIs.
  * Monitoring API for the dashboard. Counts, queue depths, latency, the log, dead letters and replay.
"""
import asyncio
import base64
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager

import httpx
import jwt
import stripe
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import cloud_setup
import config

logging.basicConfig(level=logging.INFO, format='{"ts":"%(asctime)s","level":"%(levelname)s","msg":%(message)s}')
LOG = logging.getLogger("store")
logging.getLogger("httpx").setLevel(logging.WARNING)
DB = config.DATA_DIR / "store.db"
WRITE = threading.Lock()
WAKE_RELAY = threading.Event()
STATE = {"faults": {"email_down": False, "email_fail_rate": 0.0}, "loop": None, "topic": None, "queues": {}}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
SUBSCRIBERS = set()          # (queue, filter) pairs for server-sent events

PRODUCTS = [("Kikoi beach towel", 1200), ("Ceramic coffee mug", 650), ("Solar desk lamp", 3450),
            ("Sisal shopping basket", 1800), ("Notebook set of three", 450), ("Bluetooth speaker", 4200)]
SCHEMA = """
CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY, name TEXT, price INTEGER, stock INTEGER);
CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, name TEXT, email TEXT, items TEXT, total INTEGER,
  status TEXT, payment_id TEXT, view_token TEXT, created_at REAL, paid_at REAL);
CREATE TABLE IF NOT EXISTS webhook_events (id TEXT PRIMARY KEY, type TEXT, received_at REAL);
CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE, order_id TEXT,
  type TEXT, payload TEXT, created_at REAL, published_at REAL, attempts INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sync (order_id TEXT, consumer TEXT, status TEXT, attempts INTEGER DEFAULT 0,
  error TEXT, detail TEXT, latency_ms REAL, updated_at REAL, PRIMARY KEY (order_id, consumer));
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, level TEXT, source TEXT,
  order_id TEXT, message TEXT);
"""


# ---------------------------------------------------------------- database and events
def connect():
    con = sqlite3.connect(DB, timeout=10, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


@contextmanager
def tx():
    with WRITE:
        con = connect()
        try:
            with con:
                yield con
        finally:
            con.close()


def query(sql, args=()):
    con = connect()
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def broadcast(kind, data):
    """Push to every matching server-sent-event subscriber. Safe to call from any thread."""
    loop = STATE["loop"]
    if not loop:
        return
    for q, order_id in list(SUBSCRIBERS):
        if order_id is None or data.get("order_id") == order_id:
            loop.call_soon_threadsafe(q.put_nowait, (kind, data))


def log(level, source, message, order_id=None, con=None):
    row = {"ts": time.time(), "level": level, "source": source, "order_id": order_id, "message": message}
    sql = "INSERT INTO log (ts, level, source, order_id, message) VALUES (?,?,?,?,?)"
    if con:
        con.execute(sql, tuple(row.values()))
    else:
        with tx() as c:
            c.execute(sql, tuple(row.values()))
    LOG.log(logging.WARNING if level != "info" else logging.INFO, json.dumps(f"[{source}] {message}"))
    broadcast("log", row)


def order_view(order_id):
    rows = query("SELECT * FROM orders WHERE id=?", (order_id,))
    if not rows:
        return None
    o = rows[0]
    o["items"] = json.loads(o["items"])
    o["sync"] = {r["consumer"]: r for r in query("SELECT * FROM sync WHERE order_id=?", (order_id,))}
    o.pop("view_token")
    return o


# ---------------------------------------------------------------- outbox relay (store -> SNS)
def relay_loop():
    sns, backoff = config.aws("sns"), 0.5
    while True:
        WAKE_RELAY.wait(timeout=backoff if backoff > 0.5 else 0.5)
        WAKE_RELAY.clear()
        rows = query("SELECT * FROM outbox WHERE published_at IS NULL ORDER BY seq LIMIT 100")
        for r in rows:
            try:
                sns.publish(TopicArn=STATE["topic"], Message=r["payload"],
                            MessageAttributes={"type": {"DataType": "String", "StringValue": r["type"]}})
                with tx() as con:
                    con.execute("UPDATE outbox SET published_at=?, attempts=attempts+1 WHERE seq=?",
                                (time.time(), r["seq"]))
                broadcast("published", {"order_id": r["order_id"]})
                backoff = 0.5
            except Exception as e:  # AWS unreachable: keep the row and try again later
                with tx() as con:
                    con.execute("UPDATE outbox SET attempts=attempts+1 WHERE seq=?", (r["seq"],))
                backoff = min(backoff * 2, 30)
                log("error", "store", f"Publish to SNS failed ({type(e).__name__}). Retrying in {backoff:.0f} s.",
                    r["order_id"])
                break


@asynccontextmanager
async def lifespan(app):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with tx() as con:
        con.executescript(SCHEMA)
        if not con.execute("SELECT 1 FROM products").fetchone():
            con.executemany("INSERT INTO products (name, price, stock) VALUES (?,?,500)", PRODUCTS)
    STATE["topic"], STATE["queues"] = cloud_setup.setup()
    STATE["loop"] = asyncio.get_running_loop()
    threading.Thread(target=relay_loop, daemon=True).start()
    WAKE_RELAY.set()
    yield


app = FastAPI(title="Demo shop", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=config.HERE / "static"), name="static")


# ---------------------------------------------------------------- OAuth 2.0 (client credentials)
@app.post("/oauth/token")
async def token(request: Request, authorization: str = Header(default="")):
    form = dict(await request.form())
    cid, secret = form.get("client_id", ""), form.get("client_secret", "")
    if authorization.startswith("Basic "):              # RFC 6749 section 2.3.1 allows both forms
        cid, _, secret = base64.b64decode(authorization[6:]).decode().partition(":")
    if form.get("grant_type") != "client_credentials":
        return JSONResponse({"error": "unsupported_grant_type"}, 400)
    client = config.CLIENTS.get(cid)
    if not client or not secrets.compare_digest(client[0], secret):
        return JSONResponse({"error": "invalid_client"}, 401)
    asked = set(form.get("scope", "").split()) or client[1]
    if not asked <= client[1]:
        return JSONResponse({"error": "invalid_scope"}, 400)
    now = int(time.time())
    tok = jwt.encode({"iss": config.STORE_URL, "sub": cid, "scope": " ".join(sorted(asked)), "iat": now,
                      "exp": now + config.TOKEN_TTL}, config.TOKEN_KEY, algorithm="HS256")
    return {"access_token": tok, "token_type": "Bearer", "expires_in": config.TOKEN_TTL,
            "scope": " ".join(sorted(asked))}


def require(scope):
    def check(authorization: str = Header(default="")):
        if not authorization.startswith("Bearer "):
            raise HTTPException(401, "Missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        try:
            claims = jwt.decode(authorization[7:], config.TOKEN_KEY, algorithms=["HS256"])
        except jwt.PyJWTError as e:
            raise HTTPException(401, f"Invalid token ({type(e).__name__})",
                                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'})
        if scope not in claims["scope"].split():
            raise HTTPException(403, f"Token lacks scope {scope}",
                                headers={"WWW-Authenticate": f'Bearer error="insufficient_scope" scope="{scope}"'})
        return claims
    return check


# ---------------------------------------------------------------- shop API
@app.get("/")
def shop_page():
    return FileResponse(config.HERE / "static" / "shop.html")


@app.get("/dashboard")
def dashboard_page():
    return FileResponse(config.HERE / "static" / "dashboard.html")


@app.get("/demo")
def demo_page():
    return FileResponse(config.HERE / "static" / "demo.html")


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/api/products")
def products():
    return query("SELECT * FROM products ORDER BY id")


@app.post("/api/orders")
async def create_order(request: Request):
    body = await request.json()
    name, email = str(body.get("name", "")).strip(), str(body.get("email", "")).strip()
    if not name or not EMAIL.fullmatch(email):
        raise HTTPException(400, "Name and a valid email are needed")
    stock = {p["id"]: p for p in query("SELECT * FROM products")}
    items, total = [], 0
    for it in body.get("items", []):
        p, qty = stock.get(int(it["product_id"])), int(it["qty"])
        if not p or qty < 1 or qty > p["stock"]:
            raise HTTPException(400, "Item not available in that quantity")
        items.append({"product_id": p["id"], "name": p["name"], "qty": qty, "price": p["price"]})
        total += qty * p["price"]
    if not items:
        raise HTTPException(400, "The cart is empty")
    order_id = "ORD-" + uuid.uuid4().hex[:8].upper()
    view_token = secrets.token_urlsafe(16)
    with tx() as con:
        con.execute("INSERT INTO orders VALUES (?,?,?,?,?,'pending',NULL,?,?,NULL)",
                    (order_id, name, email, json.dumps(items), total, view_token, time.time()))
    # the order id is the idempotency key, so a retried request never creates a second payment
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(f"{config.GATEWAY_URL}/v1/payment_intents", json={
            "amount": total * 100, "currency": "kes", "description": f"Demo shop order {order_id}",
            "metadata": {"order_id": order_id}},
            headers={"Authorization": f"Bearer {config.GATEWAY_API_KEY}", "Idempotency-Key": order_id})
    if r.status_code != 200:
        log("error", "store", f"Gateway refused the payment ({r.status_code})", order_id)
        raise HTTPException(502, "Payment service unavailable, please try again")
    pi = r.json()
    with tx() as con:
        con.execute("UPDATE orders SET payment_id=? WHERE id=?", (pi["id"], order_id))
        log("info", "store", f"Order created for KES {total:,}. Payment {pi['id']} opened.", order_id, con)
    return {"order_id": order_id, "view_token": view_token, "total": total, "checkout_url": pi["checkout_url"]}


def check_view(order_id, t):
    rows = query("SELECT view_token FROM orders WHERE id=?", (order_id,))
    if not rows or not secrets.compare_digest(rows[0]["view_token"], t):
        raise HTTPException(404, "Order not found")


@app.get("/api/orders/{order_id}")
def get_order(order_id: str, t: str = ""):
    check_view(order_id, t)
    return order_view(order_id)


async def sse(order_filter):
    q = asyncio.Queue()
    sub = (q, order_filter)
    SUBSCRIBERS.add(sub)
    try:
        yield "retry: 1000\n\n"
        while True:
            try:
                kind, data = await asyncio.wait_for(q.get(), timeout=15)
                yield f"event: {kind}\ndata: {json.dumps(data)}\n\n"
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
    finally:
        SUBSCRIBERS.discard(sub)


@app.get("/api/orders/{order_id}/stream")
def order_stream(order_id: str, t: str = ""):
    check_view(order_id, t)
    return StreamingResponse(sse(order_id), media_type="text/event-stream")


# ---------------------------------------------------------------- payment webhook
@app.post("/webhooks/payments")
async def payment_webhook(request: Request, stripe_signature: str = Header(default="")):
    payload = await request.body()
    try:
        event = stripe.Webhook.construct_event(payload, stripe_signature, config.WEBHOOK_SECRET, tolerance=300)
    except (stripe.SignatureVerificationError, ValueError):
        log("error", "store", "Webhook refused. Bad or missing signature.")
        raise HTTPException(400, "Invalid signature")
    event = json.loads(payload)
    pi = event["data"]["object"]
    order_id = pi.get("metadata", {}).get("order_id")
    with tx() as con:
        if con.execute("SELECT 1 FROM webhook_events WHERE id=?", (event["id"],)).fetchone():
            return {"received": True, "duplicate": True}
        con.execute("INSERT INTO webhook_events VALUES (?,?,?)", (event["id"], event["type"], time.time()))
        order = con.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order or order["payment_id"] != pi["id"] or order["total"] * 100 != pi["amount"]:
            log("error", "store", f"Webhook {event['id']} does not match any order. Ignored.", order_id, con)
            return {"received": True, "ignored": True}
        if event["type"] == "payment_intent.payment_failed":
            con.execute("UPDATE orders SET status='failed' WHERE id=? AND status='pending'", (order_id,))
            log("warn", "store", f"Payment declined ({pi['last_payment_error']['code']}).", order_id, con)
        elif event["type"] == "payment_intent.succeeded" and order["status"] != "paid":
            now = time.time()
            con.execute("UPDATE orders SET status='paid', paid_at=? WHERE id=?", (now, order_id))
            items = json.loads(order["items"])
            for it in items:
                con.execute("UPDATE products SET stock=stock-? WHERE id=?", (it["qty"], it["product_id"]))
            out = {"event_id": "oe_" + uuid.uuid4().hex[:12], "type": "OrderPaid", "occurred_at": now,
                   "order": {"order_id": order_id, "name": order["name"], "email": order["email"], "items": items,
                             "total_kes": order["total"], "payment_id": pi["id"],
                             "card_last4": pi.get("payment_method", {}).get("card", {}).get("last4")}}
            con.execute("INSERT INTO outbox (event_id, order_id, type, payload, created_at) VALUES (?,?,?,?,?)",
                        (out["event_id"], order_id, "OrderPaid", json.dumps(out), now))
            con.executemany("INSERT OR REPLACE INTO sync (order_id, consumer, status, updated_at) VALUES "
                            "(?,?,'pending',?)", [(order_id, c, now) for c in config.CONSUMERS])
            log("info", "store", f"Payment confirmed by signed webhook {event['id']}.", order_id, con)
    WAKE_RELAY.set()
    broadcast("order", {"order_id": order_id})
    return {"received": True}


# ---------------------------------------------------------------- worker status API (OAuth scope status:write)
@app.post("/api/v1/sync-status")
async def sync_status(request: Request, claims=Depends(require("status:write"))):
    b = await request.json()
    order_id, consumer, status = b["order_id"], b["consumer"], b["status"]
    with tx() as con:
        paid = con.execute("SELECT paid_at FROM orders WHERE id=?", (order_id,)).fetchone()
        latency = (b.get("at", time.time()) - paid["paid_at"]) * 1000 if paid and status == "done" else None
        con.execute("""INSERT INTO sync (order_id, consumer, status, attempts, error, detail, latency_ms, updated_at)
                       VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(order_id, consumer) DO UPDATE SET status=excluded.status,
                       attempts=excluded.attempts, error=excluded.error,
                       detail=COALESCE(excluded.detail, sync.detail),
                       latency_ms=COALESCE(excluded.latency_ms, sync.latency_ms), updated_at=excluded.updated_at""",
                    (order_id, consumer, status, b.get("attempt", 0), b.get("error"), b.get("detail"), latency,
                     time.time()))
        if b.get("message"):
            level = {"done": "info", "retry": "warn", "dead": "error"}.get(status, "info")
            log(level, consumer, b["message"], order_id, con)
    broadcast("sync", {"order_id": order_id, "consumer": consumer, "status": status})
    return {"ok": True}


@app.post("/api/v1/alerts")
async def alert(request: Request, claims=Depends(require("status:write"))):
    b = await request.json()
    log("error", "monitor", b["message"])
    broadcast("alert", {"message": b["message"]})
    return {"ok": True}


# ---------------------------------------------------------------- monitoring and operations
@app.get("/api/v1/ops/faults")
def get_faults(claims=Depends(require("ops:read"))):
    return STATE["faults"]


@app.post("/api/v1/ops/faults")
async def set_faults(request: Request, claims=Depends(require("ops:write"))):
    b, f = await request.json(), STATE["faults"]
    if "email_down" in b and bool(b["email_down"]) != f["email_down"]:
        f["email_down"] = bool(b["email_down"])
        log("warn" if f["email_down"] else "info", "ops",
            "Email service outage switched " + ("ON (test)." if f["email_down"] else "OFF."))
    if "email_fail_rate" in b:
        f["email_fail_rate"] = min(max(float(b["email_fail_rate"]), 0.0), 1.0)
        log("warn" if f["email_fail_rate"] else "info", "ops",
            f"Email service now fails {f['email_fail_rate']:.0%} of calls (test).")
    broadcast("faults", STATE["faults"])
    return STATE["faults"]


def queue_depths():
    sqs, out = config.aws("sqs"), {}
    names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"]
    for c, q in STATE["queues"].items():
        a = sqs.get_queue_attributes(QueueUrl=q["url"], AttributeNames=names)["Attributes"]
        d = sqs.get_queue_attributes(QueueUrl=q["dlq"], AttributeNames=names)["Attributes"]
        out[c] = {"waiting": int(a[names[0]]), "in_flight": int(a[names[1]]),
                  "dead": int(d[names[0]]) + int(d[names[1]])}
    return out


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return round(values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))])


@app.get("/api/v1/ops/overview")
async def overview(claims=Depends(require("ops:read"))):
    counts = {r["status"]: r["n"] for r in query("SELECT status, COUNT(*) n FROM orders GROUP BY status")}
    sync = {r["status"]: r["n"] for r in query("SELECT status, COUNT(*) n FROM sync GROUP BY status")}
    lat = [r["latency_ms"] for r in query("SELECT latency_ms FROM sync WHERE latency_ms IS NOT NULL")]
    retries = query("SELECT COUNT(*) n FROM log WHERE level='warn' AND source IN ('email','ledger','analytics')")
    out = query("SELECT COUNT(*) total, SUM(published_at IS NULL) waiting FROM outbox")[0]
    recent = query("SELECT id, name, total, status, created_at FROM orders ORDER BY created_at DESC LIMIT 6")
    for o in recent:
        o["sync"] = {r["consumer"]: r["status"] for r in query("SELECT consumer, status FROM sync WHERE order_id=?",
                                                                (o["id"],))}
    attempts = []
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            r = await client.get(f"{config.GATEWAY_URL}/v1/webhook_attempts?limit=4",
                                 headers={"Authorization": f"Bearer {config.GATEWAY_API_KEY}"})
            attempts = r.json()["data"]
    except httpx.HTTPError:
        pass
    return {"orders": counts, "published": (out["total"] or 0) - (out["waiting"] or 0),
            "outbox_waiting": out["waiting"] or 0, "sync": sync, "retries": retries[0]["n"],
            "latency": {"p50": pct(lat, 50), "p95": pct(lat, 95), "n": len(lat)},
            "queues": await asyncio.to_thread(queue_depths), "recent": recent, "faults": STATE["faults"],
            "log": query("SELECT * FROM log ORDER BY id DESC LIMIT 14"), "gateway": attempts}


@app.get("/api/v1/ops/stream")
def ops_stream(claims=Depends(require("ops:read"))):
    return StreamingResponse(sse(None), media_type="text/event-stream")


@app.post("/api/v1/ops/replay")
def replay(claims=Depends(require("ops:write"))):
    """Move every message from the dead-letter queues back to their main queues."""
    sqs, held = config.aws("sqs"), {}
    for c, q in STATE["queues"].items():
        held[c] = []
        while True:
            msgs = sqs.receive_message(QueueUrl=q["dlq"], MaxNumberOfMessages=10, WaitTimeSeconds=0,
                                       VisibilityTimeout=60).get("Messages", [])
            if not msgs:
                break
            held[c] += msgs
    total = sum(len(m) for m in held.values())
    log("info", "ops", f"Replaying {total} dead letter{'s' if total != 1 else ''} to the main queues.")
    for c, msgs in held.items():
        q = STATE["queues"][c]
        for m in msgs:
            order_id = json.loads(m["Body"])["order"]["order_id"]
            with tx() as con:
                con.execute("UPDATE sync SET status='pending', updated_at=? WHERE order_id=? AND consumer=?",
                            (time.time(), order_id, c))
            sqs.send_message(QueueUrl=q["url"], MessageBody=m["Body"])
            sqs.delete_message(QueueUrl=q["dlq"], ReceiptHandle=m["ReceiptHandle"])
    moved = {c: len(m) for c, m in held.items()}
    broadcast("replay", moved)
    return moved


@app.get("/api/v1/ops/inbox")
def inbox(claims=Depends(require("ops:read"))):
    """The last emails accepted by SES, from the copies the email worker keeps with each SES message id."""
    ddb, items, kw = config.aws("dynamodb"), [], {
        "TableName": config.TABLE_DONE, "FilterExpression": "begins_with(id, :p)",
        "ExpressionAttributeValues": {":p": {"S": "email#"}}}
    while True:
        r = ddb.scan(**kw)
        items += r["Items"]
        if "LastEvaluatedKey" not in r:
            break
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]
    items.sort(key=lambda it: it["at"]["S"], reverse=True)
    return [{k: it[k]["S"] for k in ("to", "subject", "body", "ses_id", "order_id", "at")} for it in items[:10]]


@app.get("/api/v1/ops/ses-sent")
def ses_sent(claims=Depends(require("ops:read"))):
    """SES's own count of messages sent, used by the tests to prove each email went out once."""
    return {"sent": int(config.aws("ses").get_send_quota()["SentLast24Hours"])}


@app.get("/api/v1/ledger")
def ledger(claims=Depends(require("ledger:read"))):
    ddb = config.aws("dynamodb")
    items, kw = [], {"TableName": config.TABLE_LEDGER}
    while True:
        r = ddb.scan(**kw)
        items += r["Items"]
        if "LastEvaluatedKey" not in r:
            break
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]
    plain = [{k: next(iter(v.values())) for k, v in it.items()} for it in items]
    return sorted(plain, key=lambda x: x.get("paid_at", ""), reverse=True)
