"""Steady traffic against orders-api so that faults show up in ALB metrics."""
import os
import threading
import time
import urllib.request

URL = os.environ["TARGET_URL"]
CONCURRENCY = int(os.environ.get("CONCURRENCY", "8"))
INTERVAL = float(os.environ.get("INTERVAL_SECONDS", "0.2"))


def worker():
    while True:
        try:
            urllib.request.urlopen(URL, timeout=5).read()
        except Exception:  # noqa: BLE001 - errors are expected during faults
            pass
        time.sleep(INTERVAL)


for _ in range(CONCURRENCY):
    threading.Thread(target=worker, daemon=True).start()
while True:
    time.sleep(60)
