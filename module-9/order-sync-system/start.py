"""Starts the whole system on one machine: AWS emulator, payment gateway, shop and workers.

    python start.py            # then open http://127.0.0.1:5090/ (shop) and /dashboard
    python start.py --fresh    # delete the shop database first

Ctrl+C stops everything. The emulator keeps its data in memory, so each start begins with empty queues and tables.
"""
import os
import shutil
import signal
import subprocess
import sys
import time

import httpx

import config

BIN = os.path.join(sys.prefix, "bin")          # the virtual environment this script runs in
PY = os.path.join(BIN, "python")


def wait(url, name):
    for _ in range(100):
        try:
            httpx.get(url, timeout=1)
            return
        except httpx.HTTPError:
            time.sleep(0.2)
    sys.exit(f"{name} did not start")


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))      # run the cleanup below on terminate too
    if "--fresh" in sys.argv and config.DATA_DIR.exists():
        shutil.rmtree(config.DATA_DIR)
    aws_port = config.AWS_ENDPOINT.rsplit(":", 1)[1]
    procs = [subprocess.Popen([os.path.join(BIN, "moto_server"), "-H", "127.0.0.1", "-p", aws_port],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
    wait(config.AWS_ENDPOINT + "/moto-api/", "AWS emulator")
    for mod, port in [("gateway", config.GATEWAY_PORT), ("store", config.STORE_PORT)]:
        procs.append(subprocess.Popen([PY, "-m", "uvicorn", f"{mod}:app", "--port", str(port), "--log-level",
                                       "warning"], cwd=config.HERE))
    wait(config.STORE_URL + "/healthz", "store")
    procs.append(subprocess.Popen([PY, "workers.py"], cwd=config.HERE))
    print(f"shop      {config.STORE_URL}/\ndashboard {config.STORE_URL}/dashboard\n"
          f"gateway   {config.GATEWAY_URL}\naws       {config.AWS_ENDPOINT}", flush=True)
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
