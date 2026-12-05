"""End-to-end tests. They start a second copy of the whole system on other ports with its own data folder.

    python -m pytest -q
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

TEST_ENV = {"AWS_ENDPOINT": "http://127.0.0.1:4576", "STORE_PORT": "5190", "GATEWAY_PORT": "5191",
            "DATA_DIR": tempfile.mkdtemp(prefix="ordersync-test-")}
os.environ.update(TEST_ENV)
import config  # noqa: E402  (reads the test ports above)
import gateway  # noqa: E402  (only for its sign() helper)

S, G = config.STORE_URL, config.GATEWAY_URL
API_KEY = {"Authorization": f"Bearer {config.GATEWAY_API_KEY}"}


@pytest.fixture(scope="session", autouse=True)
def system():
    out = open(os.path.join(TEST_ENV["DATA_DIR"], "system.log"), "w")
    proc = subprocess.Popen([os.path.join(sys.prefix, "bin", "python"), "start.py"], cwd=config.HERE,
                            env={**os.environ, **TEST_ENV}, stdout=out, stderr=subprocess.STDOUT)
    try:
        for _ in range(150):
            try:
                if httpx.get(f"{S}/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        time.sleep(2)            # let the workers start polling
        yield
    finally:
        proc.terminate()
    proc.wait(timeout=10)


def token(client, secret=None, scope=None):
    data = {"grant_type": "client_credentials", "client_id": client,
            "client_secret": secret or config.CLIENTS[client][0]}
    if scope:
        data["scope"] = scope
    return httpx.post(f"{S}/oauth/token", data=data)


def ops():
    return {"Authorization": "Bearer " + token("ops-dashboard").json()["access_token"]}


def place(items=((1, 1),), email="test@example.com"):
    r = httpx.post(f"{S}/api/orders", json={"name": "Test Customer", "email": email,
                                            "items": [{"product_id": p, "qty": q} for p, q in items]})
    assert r.status_code == 200, r.text
    o = r.json()
    o["pi"] = o["checkout_url"].rsplit("/", 1)[1]
    return o


def pay(o, card="4242424242424242"):
    return httpx.post(f"{G}/checkout/{o['pi']}/pay", json={"card": card}).json()


def view(o):
    return httpx.get(f"{S}/api/orders/{o['order_id']}?t={o['view_token']}").json()


def wait_for(fn, timeout=12):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.2)
    raise AssertionError("condition not met in time")


def all_done(o):
    return lambda: (lambda v: v if len(v["sync"]) == 3 and all(s["status"] == "done" for s in v["sync"].values())
                    else None)(view(o))


def inbox_subjects():
    return [m["subject"] for m in httpx.get(f"{S}/api/v1/ops/inbox", headers=ops()).json()]


def ses_sent():
    """SES's own count of emails sent so far."""
    return httpx.get(f"{S}/api/v1/ops/ses-sent", headers=ops()).json()["sent"]


# ---------------------------------------------------------------- security
def test_oauth_client_credentials_and_scopes():
    assert httpx.get(f"{S}/api/v1/ops/overview").status_code == 401
    assert token("ops-dashboard", secret="wrong").json()["error"] == "invalid_client"
    assert token("finance-report", scope="ops:write").json()["error"] == "invalid_scope"
    fin = {"Authorization": "Bearer " + token("finance-report").json()["access_token"]}
    r = httpx.get(f"{S}/api/v1/ops/overview", headers=fin)
    assert r.status_code == 403 and "insufficient_scope" in r.headers["www-authenticate"]
    assert httpx.get(f"{S}/api/v1/ledger", headers=fin).status_code == 200
    bad = {"Authorization": "Bearer " + token("finance-report").json()["access_token"][:-4] + "abcd"}
    assert httpx.get(f"{S}/api/v1/ledger", headers=bad).status_code == 401


def test_gateway_needs_api_key():
    r = httpx.post(f"{G}/v1/payment_intents", json={"amount": 100})
    assert r.status_code == 401


def test_forged_webhook_is_refused():
    o = place()
    pi = httpx.get(f"{G}/v1/payment_intents/{o['pi']}", headers=API_KEY).json()
    pi["status"] = "succeeded"
    event = json.dumps({"id": "evt_forged", "object": "event", "type": "payment_intent.succeeded",
                        "data": {"object": pi}})
    r = httpx.post(f"{S}/webhooks/payments", content=event,
                   headers={"Stripe-Signature": gateway.sign(event, "whsec_not_the_real_secret")})
    assert r.status_code == 400
    old = gateway.sign(event, config.WEBHOOK_SECRET, t=int(time.time()) - 3600)   # replayed hour-old event
    assert httpx.post(f"{S}/webhooks/payments", content=event, headers={"Stripe-Signature": old}).status_code == 400
    assert view(o)["status"] == "pending"


# ---------------------------------------------------------------- happy path and consistency
def test_paid_order_reaches_email_ledger_and_analytics():
    fin = {"Authorization": "Bearer " + token("finance-report").json()["access_token"]}
    sales_before = {}
    ddb = config.aws("dynamodb")
    for it in ddb.scan(TableName=config.TABLE_SALES)["Items"]:
        sales_before[it["product"]["S"]] = int(it["units"]["N"])
    sent = ses_sent()
    o = place(items=((3, 2), (5, 1)))
    assert pay(o)["status"] == "succeeded"
    v = wait_for(all_done(o))
    assert v["status"] == "paid"
    rows = [r for r in httpx.get(f"{S}/api/v1/ledger", headers=fin).json() if r["order_id"] == o["order_id"]]
    assert len(rows) == 1 and rows[0]["total_kes"] == str(2 * 3450 + 450)
    assert f"Order {o['order_id']} confirmed" in inbox_subjects()
    assert ses_sent() == sent + 1
    sales = {it["product"]["S"]: int(it["units"]["N"]) for it in ddb.scan(TableName=config.TABLE_SALES)["Items"]}
    assert sales["Solar desk lamp"] - sales_before.get("Solar desk lamp", 0) == 2
    assert sales["Notebook set of three"] - sales_before.get("Notebook set of three", 0) == 1


def test_declined_card_sends_nothing_onward():
    o = place()
    assert pay(o, "4000000000000002")["status"] == "declined"
    v = wait_for(lambda: (lambda v: v if v["status"] == "failed" else None)(view(o)))
    assert v["sync"] == {}


def test_duplicate_webhook_is_processed_once():
    o = place(items=((4, 1),))
    stock = lambda: next(p["stock"] for p in httpx.get(f"{S}/api/products").json() if p["id"] == 4)
    before, sent = stock(), ses_sent()
    pi = httpx.get(f"{G}/v1/payment_intents/{o['pi']}", headers=API_KEY).json()
    pi["status"] = "succeeded"
    event = json.dumps({"id": "evt_dup_test", "object": "event", "type": "payment_intent.succeeded",
                        "data": {"object": pi}})
    for _ in range(3):
        r = httpx.post(f"{S}/webhooks/payments", content=event,
                       headers={"Stripe-Signature": gateway.sign(event, config.WEBHOOK_SECRET)})
        assert r.status_code == 200
    assert r.json().get("duplicate") is True
    wait_for(all_done(o))
    assert stock() == before - 1
    assert ses_sent() == sent + 1


def test_redelivered_queue_message_changes_nothing():
    """SQS may deliver a message twice. Each handler must give the same result."""
    o = place(items=((6, 1),))
    pay(o)
    wait_for(all_done(o))
    ddb, sqs = config.aws("dynamodb"), config.aws("sqs")
    units = lambda: int(ddb.get_item(TableName=config.TABLE_SALES,
                                     Key={"product": {"S": "Bluetooth speaker"}})["Item"]["units"]["N"])
    before, sent = units(), ses_sent()
    # rebuild the exact event the store published, from the outbox
    import sqlite3
    con = sqlite3.connect(os.path.join(TEST_ENV["DATA_DIR"], "store.db"))
    payload = con.execute("SELECT payload FROM outbox WHERE order_id=?", (o["order_id"],)).fetchone()[0]
    con.close()
    for c in ("email", "analytics", "ledger"):
        sqs.send_message(QueueUrl=sqs.get_queue_url(QueueName=config.queue_name(c))["QueueUrl"], MessageBody=payload)
    time.sleep(3)
    assert units() == before
    assert ses_sent() == sent


# ---------------------------------------------------------------- error handling
def test_gateway_retries_a_failing_webhook_endpoint():
    calls = []

    class Flaky(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(time.time())
            self.send_response(500 if len(calls) <= 2 else 200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Flaky)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ep = httpx.post(f"{G}/v1/webhook_endpoints", headers=API_KEY,
                    json={"url": f"http://127.0.0.1:{srv.server_port}/hook"}).json()
    try:
        pay(place())
        wait_for(lambda: len(calls) >= 3, timeout=10)
        attempts = [a for a in httpx.get(f"{G}/v1/webhook_attempts", headers=API_KEY).json()["data"]
                    if a["endpoint"] == ep["id"]]
        assert [a["ok"] for a in sorted(attempts, key=lambda a: a["attempt"])] == [False, False, True]
        assert calls[2] - calls[1] >= 1.8          # the gap grows (1 s, then 2 s)
    finally:
        httpx.delete(f"{G}/v1/webhook_endpoints/{ep['id']}", headers=API_KEY)
        srv.shutdown()


def test_outage_goes_to_dead_letters_then_replay_delivers_once():
    h = ops()
    httpx.post(f"{S}/api/v1/ops/faults", headers=h, json={"email_down": True})
    time.sleep(1.5)
    sent = ses_sent()
    try:
        o = place(email="outage@example.com")
        pay(o)
        v = wait_for(lambda: (lambda v: v if v["sync"].get("email", {}).get("status") == "dead" else None)(view(o)),
                     timeout=20)
        assert v["sync"]["email"]["attempts"] == config.MAX_RECEIVES
        assert v["sync"]["ledger"]["status"] == "done"          # other consumers are not held up
        wait_for(lambda: httpx.get(f"{S}/api/v1/ops/overview", headers=h).json()["queues"]["email"]["dead"] == 1)
        wait_for(lambda: any(l["source"] == "monitor" and "shop-email-dlq" in l["message"]
                             for l in httpx.get(f"{S}/api/v1/ops/overview", headers=h).json()["log"]))
    finally:
        httpx.post(f"{S}/api/v1/ops/faults", headers=h, json={"email_down": False})
    time.sleep(1.5)
    assert httpx.post(f"{S}/api/v1/ops/replay", headers=h).json()["email"] == 1
    wait_for(all_done(o))
    assert ses_sent() == sent + 1


def test_handler_reports_only_the_failed_record():
    """Lambda partial batch response. A temporary error is returned for retry. Bad data is parked at once."""
    import workers
    good = {"event_id": "oe_handler_test", "type": "OrderPaid", "occurred_at": time.time(),
            "order": {"order_id": "ORD-HANDLER", "name": "A", "email": "a@example.com", "total_kes": 450,
                      "payment_id": "pi_x", "items": [{"product_id": 5, "name": "Notebook set of three",
                                                       "qty": 1, "price": 450}]}}
    bad = {**good, "event_id": "oe_bad", "order": {**good["order"], "items": None}}
    rec = lambda mid, body: {"messageId": mid, "body": json.dumps(body), "attributes": {"ApproximateReceiveCount": "1"}}
    sqs = config.aws("sqs")
    dlq = sqs.get_queue_url(QueueName=config.queue_name("ledger", dead=True))["QueueUrl"]
    out = workers.ledger_handler({"Records": [rec("m1", good), rec("m2", bad)]})
    assert out == {"batchItemFailures": []}                      # m1 done, m2 parked
    parked = sqs.receive_message(QueueUrl=dlq, WaitTimeSeconds=1).get("Messages", [])
    assert [json.loads(m["Body"])["event_id"] for m in parked] == ["oe_bad"]
    workers.FAULTS["email_down"] = True
    out = workers.email_handler({"Records": [rec("m3", {**good, "event_id": "oe_email_test"})]})
    workers.FAULTS["email_down"] = False
    assert out == {"batchItemFailures": [{"itemIdentifier": "m3"}]}


def test_shop_refuses_a_bad_email_address():
    r = httpx.post(f"{S}/api/orders", json={"name": "X", "email": "a@example.comb@example.com",
                                            "items": [{"product_id": 1, "qty": 1}]})
    assert r.status_code == 400
