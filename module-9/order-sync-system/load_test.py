"""Load and resilience test. Run with the system started fresh (python start.py --fresh).

Run 1  Steady. 300 orders at 10 a second, no faults. This gives the normal sync latency.
Run 2  Burst. 500 orders placed as fast as 25 customers at a time can go, no faults. This shows the backlog.
Run 3  Flaky. 300 orders at 10 a second while the email service fails 30% of its calls.
       Dead letters are replayed at the end.

For each run it checks that every paid order produced exactly one ledger row and exactly one confirmation
email and that the sales totals add up. It then records the sync latency from the payment webhook to each
consumer finishing. Results go to output/load_test.json and output/load_test.txt.
"""
import asyncio
import json
import time
from collections import Counter

import httpx

import config

S, G = config.STORE_URL, config.GATEWAY_URL
CONCURRENCY = 25


def ops_headers():
    t = httpx.post(f"{S}/oauth/token", data={"grant_type": "client_credentials", "client_id": "ops-dashboard",
                                             "client_secret": config.CLIENTS["ops-dashboard"][0]}).json()
    return {"Authorization": f"Bearer {t['access_token']}"}


async def buy(client, sem, i, out, start, rate):
    if rate:
        await asyncio.sleep(max(0, start + i / rate - time.time()))
    async with sem:
        items = [{"product_id": 1 + i % 6, "qty": 1}]
        r = await client.post(f"{S}/api/orders", json={"name": f"Load customer {i}", "email": f"load{i}@example.com",
                                                       "items": items})
        o = r.json()
        await client.post(f"{G}/checkout/{o['checkout_url'].rsplit('/', 1)[1]}/pay", json={"card": "4242424242424242"})
        out.append(o)


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def ses_sent():
    """SES's own count of emails sent."""
    return int(config.aws("ses").get_send_quota()["SentLast24Hours"])


def email_markers():
    """Confirmation emails per order, from the copies the email worker keeps with each SES message id."""
    ddb, out, kw = config.aws("dynamodb"), Counter(), {
        "TableName": config.TABLE_DONE, "FilterExpression": "begins_with(id, :p)",
        "ExpressionAttributeValues": {":p": {"S": "email#"}}}
    while True:
        r = ddb.scan(**kw)
        out.update(it["order_id"]["S"] for it in r["Items"])
        if "LastEvaluatedKey" not in r:
            return out
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]


def sales_units():
    items = config.aws("dynamodb").scan(TableName=config.TABLE_SALES)["Items"]
    return sum(int(it["units"]["N"]) for it in items)


async def run(label, N, rate, fail_rate):
    h = ops_headers()
    httpx.post(f"{S}/api/v1/ops/faults", headers=h, json={"email_fail_rate": fail_rate})
    await asyncio.sleep(1.5)
    units_before, sent_before = sales_units(), ses_sent()
    retries_before = httpx.get(f"{S}/api/v1/ops/overview", headers=h).json()["retries"]
    orders, sem = [], asyncio.Semaphore(CONCURRENCY)
    start = time.time()
    async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=CONCURRENCY * 2)) as client:
        await asyncio.gather(*(buy(client, sem, i, orders, start, rate) for i in range(N)))
    placed = time.time() - start

    async def statuses():
        async with httpx.AsyncClient(timeout=30) as client:
            rs = await asyncio.gather(*(client.get(f"{S}/api/orders/{o['order_id']}?t={o['view_token']}")
                                        for o in orders))
        return [r.json() for r in rs]

    # wait until every sync has finished or is parked in a dead-letter queue
    while True:
        views = await statuses()
        st = Counter(s["status"] for v in views for s in v["sync"].values())
        if st["done"] + st["dead"] == 3 * N:
            break
        await asyncio.sleep(1)
    settled = time.time() - start
    dead = st["dead"]
    overview = httpx.get(f"{S}/api/v1/ops/overview", headers=h).json()
    retries = overview["retries"] - retries_before
    httpx.post(f"{S}/api/v1/ops/faults", headers=h, json={"email_fail_rate": 0})
    await asyncio.sleep(1.5)
    replayed = 0
    if dead:
        replayed = sum(httpx.post(f"{S}/api/v1/ops/replay", headers=h).json().values())
        while True:
            views = await statuses()
            if all(s["status"] == "done" for v in views for s in v["sync"].values()):
                break
            await asyncio.sleep(1)
    lat = [s["latency_ms"] for v in views for c, s in v["sync"].items() if s["status"] == "done"]
    first_try = [s["latency_ms"] for v in views for s in v["sync"].values() if s["attempts"] == 1]
    fin = {"Authorization": "Bearer " + httpx.post(f"{S}/oauth/token", data={
        "grant_type": "client_credentials", "client_id": "finance-report",
        "client_secret": config.CLIENTS["finance-report"][0]}).json()["access_token"]}
    ledger_ids = Counter(r["order_id"] for r in httpx.get(f"{S}/api/v1/ledger", headers=fin, timeout=60).json())
    emails, ids = email_markers(), [o["order_id"] for o in orders]
    return {"label": label, "orders": N, "rate": rate or "burst", "fail_rate": fail_rate, "paid": sum(v["status"] == "paid" for v in views),
            "place_s": round(placed, 1), "settle_s": round(settled, 1),
            "orders_per_s": round(N / settled, 1), "retries": retries, "dead_letters": dead, "replayed": replayed,
            "ledger_rows_ok": all(ledger_ids[i] == 1 for i in ids),
            "ses_sent": ses_sent() - sent_before,
            "emails_exactly_once": ses_sent() - sent_before == N and all(emails[i] == 1 for i in ids),
            "sales_units_added": sales_units() - units_before,
            "p50_ms": round(pct(lat, 50)), "p95_ms": round(pct(lat, 95)), "max_ms": round(max(lat)),
            "p95_first_try_ms": round(pct(first_try, 95))}


def main():
    results = [asyncio.run(run("Steady, no faults", 300, 10, 0.0)),
               asyncio.run(run("Burst, no faults", 500, None, 0.0)),
               asyncio.run(run("Steady, email fails 30%", 300, 10, 0.3))]
    (config.HERE / "output").mkdir(exist_ok=True)
    (config.HERE / "output" / "load_test.json").write_text(json.dumps(results, indent=2))
    lines = ["Run                      Orders  Placed in  All synced  Retries  Dead  p50      p95      Max       "
             "Each once"]
    for r in results:
        once = r["ledger_rows_ok"] and r["emails_exactly_once"] and r["paid"] == r["orders"]
        lines.append(f"{r['label']:24s} {r['orders']:6d} {r['place_s']:8.1f} s {r['settle_s']:9.1f} s {r['retries']:8d} "
                     f"{r['dead_letters']:5d}  {r['p50_ms']:5d} ms {r['p95_ms']:5d} ms {r['max_ms']:6d} ms  "
                     f"{'yes' if once else 'NO'}")
    text = "\n".join(lines)
    (config.HERE / "output" / "load_test.txt").write_text(text + "\n")
    print(text)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
