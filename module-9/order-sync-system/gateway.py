"""Payment gateway sandbox, modeled on the Stripe API (port 5091).

It stands in for the third-party payment service so the project runs without an outside account.
It behaves the way Stripe does in the parts that matter for integration.
  * API calls need the secret API key as a Bearer token.
  * POST /v1/payment_intents accepts an Idempotency-Key header. A repeated key returns the first result.
  * A hosted checkout page takes the card. Stripe's published test cards are used
    (4242 4242 4242 4242 succeeds, 4000 0000 0000 0002 is declined, 4000 0000 0000 9995 has no funds).
  * The result is sent to each webhook endpoint as a signed event. The Stripe-Signature header is
    t=<unix time>,v1=<HMAC-SHA256 of "t.payload" with the endpoint secret>, so Stripe's own library verifies it.
  * A delivery that fails or gets a non-2xx reply is retried with growing gaps (Stripe retries for 3 days,
    the sandbox compresses that to 1, 2, 4, 8 and 16 seconds).
"""
import asyncio
import hashlib
import hmac
import html
import json
import secrets
import time

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

import config

app = FastAPI(title="Payment gateway sandbox")
app.mount("/static/vendor", StaticFiles(directory=config.HERE / "static" / "vendor"), name="vendor")
INTENTS, IDEMPOTENCY, ENDPOINTS, ATTEMPTS = {}, {}, {}, []
RETRY_GAPS = [0, 1, 2, 4, 8, 16]
TEST_CARDS = {"4242424242424242": None, "4000000000000002": "card_declined",
              "4000000000009995": "insufficient_funds"}
ENDPOINTS["we_store"] = {"id": "we_store", "url": f"{config.STORE_URL}/webhooks/payments",
                         "secret": config.WEBHOOK_SECRET}


def api_key(authorization: str = Header(default="")):
    if not hmac.compare_digest(authorization, f"Bearer {config.GATEWAY_API_KEY}"):
        raise HTTPException(401, {"error": {"type": "authentication_error", "message": "Invalid API key"}})


def new_id(prefix):
    return f"{prefix}_{secrets.token_hex(8)}"


def sign(payload: str, secret: str, t: int = None) -> str:
    t = t or int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.{payload}".encode(), hashlib.sha256).hexdigest()
    return f"t={t},v1={sig}"


@app.post("/v1/payment_intents", dependencies=[Depends(api_key)])
async def create_intent(request: Request, idempotency_key: str = Header(default="")):
    if idempotency_key and idempotency_key in IDEMPOTENCY:
        return INTENTS[IDEMPOTENCY[idempotency_key]]
    body = await request.json()
    if not isinstance(body.get("amount"), int) or body["amount"] <= 0:
        raise HTTPException(400, {"error": {"type": "invalid_request_error", "message": "amount must be > 0"}})
    pi = {"id": new_id("pi"), "object": "payment_intent", "amount": body["amount"],
          "currency": body.get("currency", "kes"), "description": body.get("description", ""),
          "metadata": body.get("metadata", {}), "status": "requires_payment_method", "created": int(time.time()),
          "last_payment_error": None}
    pi["checkout_url"] = f"{config.GATEWAY_URL}/checkout/{pi['id']}"
    INTENTS[pi["id"]] = pi
    if idempotency_key:
        IDEMPOTENCY[idempotency_key] = pi["id"]
    return pi


@app.get("/v1/payment_intents/{pi_id}", dependencies=[Depends(api_key)])
def get_intent(pi_id: str):
    if pi_id not in INTENTS:
        raise HTTPException(404, {"error": {"type": "invalid_request_error", "message": "No such payment_intent"}})
    return INTENTS[pi_id]


@app.post("/v1/webhook_endpoints", dependencies=[Depends(api_key)])
async def add_endpoint(request: Request):
    body = await request.json()
    ep = {"id": new_id("we"), "url": body["url"], "secret": "whsec_" + secrets.token_hex(16)}
    ENDPOINTS[ep["id"]] = ep
    return ep


@app.delete("/v1/webhook_endpoints/{ep_id}", dependencies=[Depends(api_key)])
def remove_endpoint(ep_id: str):
    ENDPOINTS.pop(ep_id, None)
    return {"id": ep_id, "deleted": True}


@app.get("/v1/webhook_attempts", dependencies=[Depends(api_key)])
def attempts(limit: int = 50):
    return {"data": ATTEMPTS[-limit:][::-1]}


async def deliver(event: dict, ep: dict):
    payload = json.dumps(event, separators=(",", ":"))
    async with httpx.AsyncClient(timeout=5) as client:
        for n, gap in enumerate(RETRY_GAPS, start=1):
            await asyncio.sleep(gap)
            start = time.perf_counter()
            try:
                r = await client.post(ep["url"], content=payload, headers={
                    "Content-Type": "application/json", "Stripe-Signature": sign(payload, ep["secret"])})
                result, ok = r.status_code, 200 <= r.status_code < 300
            except httpx.HTTPError as e:
                result, ok = type(e).__name__, False
            ATTEMPTS.append({"event": event["id"], "type": event["type"], "endpoint": ep["id"], "attempt": n,
                             "result": result, "ok": ok, "ms": round((time.perf_counter() - start) * 1000, 1),
                             "at": time.time()})
            del ATTEMPTS[:-500]
            if ok:
                return


@app.post("/checkout/{pi_id}/pay")
async def pay(pi_id: str, request: Request):
    pi = INTENTS.get(pi_id)
    if not pi:
        raise HTTPException(404, "No such payment")
    if pi["status"] == "succeeded":
        return {"status": pi["status"]}
    card = "".join(ch for ch in (await request.json()).get("card", "") if ch.isdigit())
    if card not in TEST_CARDS:
        raise HTTPException(400, "Sandbox mode. Use a test card such as 4242 4242 4242 4242.")
    decline = TEST_CARDS[card]
    pi["status"] = "requires_payment_method" if decline else "succeeded"
    pi["last_payment_error"] = {"code": decline} if decline else None
    pi["payment_method"] = {"card": {"brand": "visa", "last4": card[-4:]}}
    event = {"id": new_id("evt"), "object": "event", "api_version": "sandbox", "created": int(time.time()),
             "type": "payment_intent.payment_failed" if decline else "payment_intent.succeeded",
             "data": {"object": dict(pi)}}
    for ep in list(ENDPOINTS.values()):
        asyncio.create_task(deliver(event, ep))
    return {"status": "declined" if decline else "succeeded", "decline_code": decline}


@app.get("/checkout/{pi_id}", response_class=HTMLResponse)
def checkout_page(pi_id: str):
    pi = INTENTS.get(pi_id)
    if not pi:
        raise HTTPException(404, "No such payment")
    amount = f"{pi['currency'].upper()} {pi['amount'] / 100:,.2f}"
    return (config.HERE / "static" / "checkout.html").read_text(encoding="utf-8") \
        .replace("{{PI}}", pi_id).replace("{{AMOUNT}}", amount).replace("{{DESC}}", html.escape(pi["description"]))
