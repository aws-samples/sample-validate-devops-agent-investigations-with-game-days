"""reporting-worker: light periodic work. In S5, FIS stresses its CPU to fire an unrelated alarm."""
import json
import time

while True:
    started = time.time()
    total = sum(i * i for i in range(200_000))
    print(json.dumps({"service": "reporting-worker", "message": "report batch done",
                      "ms": round((time.time() - started) * 1000), "checksum": total % 997}), flush=True)
    time.sleep(4)
