"""Load test for the WebSocket fan-out and the reconnect sync.

Part 1 opens many WebSocket clients (split over several processes so the test clients are not the bottleneck), then
an organizer posts live updates through the REST API. Every client records when each update arrives. The report
gives the delay from the REST call to delivery on the screens and checks that no client missed an update.

Part 2 disconnects a group of clients, posts more updates while they are away, reconnects them with ?since= and
checks that each one receives exactly the updates it missed.

Run the server first (python seed.py; uvicorn server:app --port 5088), then: python load_test.py
Results are written to output/load_test.txt and output/load_test.json.
"""
import asyncio
import json
import multiprocessing as mp
import statistics
import time
from pathlib import Path

import httpx
import websockets

HERE = Path(__file__).parent
BASE = "http://127.0.0.1:5088"
WS = "ws://127.0.0.1:5088/ws"
ORGANIZER, EVENT = 1, 1
STUDENT_IDS = range(3, 63)
UPDATES = 20
GAP = 0.25                     # seconds between organizer updates
WORKERS = 4
SIZES = [500, 1000, 2000, 4000]


# ------------------------------------------------------------------ part 1 (worker processes)
async def worker_main(n, ready, go, out, first_user):
    arrivals = [dict() for _ in range(n)]
    socks = []
    for i in range(n):
        uid = STUDENT_IDS[(first_user + i) % len(STUDENT_IDS)]
        ws = await websockets.connect(f"{WS}?user_id={uid}", max_queue=None, open_timeout=60)
        await ws.recv()                                    # hello
        socks.append(ws)
    ready.set()

    async def listen(i, ws):
        try:
            while len(arrivals[i]) < UPDATES:
                msg = json.loads(await asyncio.wait_for(ws.recv(), 30))
                if msg["type"] == "change":
                    arrivals[i][msg["seq"]] = time.time()
        except Exception:
            pass

    await asyncio.gather(*(listen(i, ws) for i, ws in enumerate(socks)))
    for ws in socks:
        await ws.close()
    out.put(arrivals)


def worker(n, ready, go, out, first_user):
    asyncio.run(worker_main(n, ready, go, out, first_user))


def fanout_test(clients):
    per = clients // WORKERS
    ready = [mp.Event() for _ in range(WORKERS)]
    out = mp.Queue()
    procs = [mp.Process(target=worker, args=(per, ready[w], None, out, w * per)) for w in range(WORKERS)]
    for p in procs:
        p.start()
    for r in ready:
        r.wait(120)
    connected = httpx.get(f"{BASE}/api/stats").json()["clients"]

    sent = {}
    with httpx.Client(base_url=BASE, timeout=30) as http:
        for k in range(UPDATES):
            t = time.time()
            r = http.post(f"/api/events/{EVENT}/live",
                          json={"user_id": ORGANIZER, "action": "comment", "text": f"Load test update {k + 1}"})
            sent[r.json()["event"]["rev"]] = t
            time.sleep(GAP)
    results = []
    for _ in procs:
        results += out.get(timeout=120)
    for p in procs:
        p.join()

    delays, missing = [], 0
    for arrivals in results:
        missing += len(set(sent) - set(arrivals))
        delays += [(arrivals[s] - t) * 1000 for s, t in sent.items() if s in arrivals]
    delays.sort()
    q = lambda f: delays[int(f * (len(delays) - 1))]
    return {"clients": clients, "connected": connected, "updates": UPDATES, "deliveries": len(delays),
            "missing": missing, "p50_ms": round(q(0.5), 1), "p95_ms": round(q(0.95), 1), "max_ms": round(delays[-1], 1),
            "mean_ms": round(statistics.fmean(delays), 1)}


# ------------------------------------------------------------------ part 2 (reconnect sync)
async def reconnect_test(clients=400, away=100, missed=10):
    socks, last = [], 0
    for i in range(clients):
        ws = await websockets.connect(f"{WS}?user_id={STUDENT_IDS[i % len(STUDENT_IDS)]}", max_queue=None)
        last = json.loads(await ws.recv())["last_seq"]
        socks.append(ws)
    for ws in socks[:away]:                               # these phones lose their connection
        await ws.close()
    async with httpx.AsyncClient(base_url=BASE) as http:
        for k in range(missed):
            await http.post(f"/api/events/{EVENT}/live",
                            json={"user_id": ORGANIZER, "action": "comment", "text": f"While offline {k + 1}"})
    expected = list(range(last + 1, last + missed + 1))
    exact = 0
    t0 = time.time()
    for i in range(away):
        ws = await websockets.connect(f"{WS}?user_id={STUDENT_IDS[i % len(STUDENT_IDS)]}&since={last}", max_queue=None)
        msg = json.loads(await ws.recv())
        exact += msg["type"] == "sync" and [c["seq"] for c in msg["changes"]] == expected
        socks[i] = ws
    resync_ms = (time.time() - t0) * 1000 / away
    for ws in socks:
        await ws.close()
    return {"clients": clients, "disconnected": away, "missed_updates": missed, "exact_catch_up": exact,
            "mean_reconnect_and_sync_ms": round(resync_ms, 1)}


def main():
    rows = []
    for n in SIZES:
        r = fanout_test(n)
        rows.append(r)
        print(r)
        time.sleep(2)
    rec = asyncio.run(reconnect_test())
    print(rec)
    lines = ["WebSocket fan-out load test (server and test clients on one laptop, one uvicorn process)", "",
             f"Each run: {UPDATES} live updates posted by the organizer {GAP} s apart, delay measured from the REST "
             "call to arrival on every client", "",
             "   clients   deliveries   missing   p50 ms   p95 ms   max ms"]
    for r in rows:
        lines.append(f"{r['clients']:>10,} {r['deliveries']:>12,} {r['missing']:>9} {r['p50_ms']:>8} "
                     f"{r['p95_ms']:>8} {r['max_ms']:>8}")
    lines += ["", f"Reconnect sync: {rec['disconnected']} of {rec['clients']} clients dropped, {rec['missed_updates']} "
              f"updates posted while away, {rec['exact_catch_up']} of {rec['disconnected']} received exactly the "
              f"missed updates on reconnect (mean {rec['mean_reconnect_and_sync_ms']} ms per reconnect)."]
    out = HERE / "output"
    out.mkdir(exist_ok=True)
    (out / "load_test.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "load_test.json").write_text(json.dumps({"fanout": rows, "reconnect": rec}, indent=2), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
