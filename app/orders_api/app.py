"""orders-api: a tiny HTTP service backed by Aurora PostgreSQL, with an explicit connection pool.

POOL_SIZE controls the pool (S4 sets it to 1). Errors are emitted as CloudWatch embedded metric
format (EMF) log lines, so they become metrics without extra agents.
"""
import json
import os
import queue
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pg8000.native

POOL_SIZE = int(os.environ.get("POOL_SIZE", "10"))
ACQUIRE_TIMEOUT = float(os.environ.get("POOL_ACQUIRE_TIMEOUT", "2"))
SERVICE = os.environ.get("SERVICE_NAME", "orders-api")
SSL_CTX = ssl.create_default_context(cafile="/app/rds-global-bundle.pem")


def log(level, message, **fields):
    print(json.dumps({"level": level, "service": SERVICE, "message": message, **fields}), flush=True)


def emf(metric, value=1):
    print(json.dumps({
        "_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
            "Namespace": "GameDay/OrdersApi", "Dimensions": [["Service"]],
            "Metrics": [{"Name": metric, "Unit": "Count"}]}]},
        "Service": SERVICE, metric: value}), flush=True)


def connect():
    return pg8000.native.Connection(user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
                                    host=os.environ["DB_HOST"], database=os.environ.get("DB_NAME", "orders"),
                                    timeout=5, ssl_context=SSL_CTX)


class Pool:
    def __init__(self, size):
        self._idle, self._slots = queue.Queue(), threading.BoundedSemaphore(size)

    def acquire(self):
        if not self._slots.acquire(timeout=ACQUIRE_TIMEOUT):
            raise TimeoutError(f"connection pool exhausted (POOL_SIZE={POOL_SIZE})")
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            try:
                return connect()
            except Exception:
                self._slots.release()
                raise

    def release(self, conn, broken=False):
        if broken:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        else:
            self._idle.put(conn)
        self._slots.release()


POOL = Pool(POOL_SIZE)


def init_schema():
    while True:
        try:
            conn = connect()
            conn.run("CREATE TABLE IF NOT EXISTS orders (id bigserial PRIMARY KEY, created_at timestamptz NOT NULL)")
            conn.run("CREATE INDEX IF NOT EXISTS orders_created_at_idx ON orders (created_at)")
            conn.close()
            log("info", "schema ready")
            return
        except Exception as exc:  # noqa: BLE001
            log("warn", "database not ready, retrying", error=str(exc))
            time.sleep(5)


PROBE_INTERVAL = float(os.environ.get("DB_PROBE_INTERVAL_SECONDS", "15"))
PROBE_STATE = {"ok": None, "at": 0.0, "error": None}


def db_probe():
    """Background check of the database on its own connection (not the pool, so S4's POOL_SIZE=1 doesn't
    affect it). Failures become the DbProbeFailures metric, which the baseline alarm watches. This catches
    a broken baseline (for example, a driver bug that fails every connection) while /health stays shallow."""
    conn = None
    while True:
        try:
            if conn is None:
                conn = connect()
            conn.run("SELECT 1")
            PROBE_STATE.update(ok=True, at=time.time(), error=None)
        except Exception as exc:  # noqa: BLE001
            PROBE_STATE.update(ok=False, at=time.time(), error=str(exc)[:200])
            emf("DbProbeFailures")
            log("error", "database probe failed", error=str(exc))
            try:
                if conn is not None:
                    conn.close()
            except Exception:  # noqa: BLE001
                pass
            conn = None
        time.sleep(PROBE_INTERVAL)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":  # liveness only: used by the load balancer
            return self._send(200, {"ok": True})
        if self.path == "/health/deep":  # for people and scripts, not for the load balancer
            fresh = time.time() - PROBE_STATE["at"] < 3 * PROBE_INTERVAL
            ok = bool(PROBE_STATE["ok"]) and fresh
            return self._send(200 if ok else 503, {"ok": ok, "db_probe": PROBE_STATE, "pool_size": POOL_SIZE})
        if self.path != "/orders":
            return self._send(404, {"error": "not found"})
        started = time.time()
        try:
            conn = POOL.acquire()
        except TimeoutError as exc:
            emf("PoolTimeouts")
            log("error", str(exc), pool_size=POOL_SIZE)
            return self._send(503, {"error": "busy"})
        except Exception as exc:  # noqa: BLE001
            emf("DbConnectionErrors")
            log("error", "database connection failed", error=str(exc))
            return self._send(500, {"error": "database unavailable"})
        try:
            conn.run("INSERT INTO orders (created_at) VALUES (now())")
            # SKIP LOCKED: concurrent requests skip rows another request is deleting. Without it, two requests
            # deleting overlapping rows could deadlock (PostgreSQL 40P01), which fired the s03 alarm with no fault.
            conn.run("DELETE FROM orders WHERE id IN (SELECT id FROM orders WHERE created_at < now() - interval '10 minutes'"
                     " ORDER BY id LIMIT 1000 FOR UPDATE SKIP LOCKED)")
            count = conn.run("SELECT count(*) FROM orders WHERE created_at > now() - interval '1 minute'")[0][0]
            POOL.release(conn)
            return self._send(200, {"orders": count, "ms": round((time.time() - started) * 1000)})
        except Exception as exc:  # noqa: BLE001
            POOL.release(conn, broken=True)
            emf("DbConnectionErrors")
            log("error", "database query failed", error=str(exc))
            return self._send(500, {"error": "database error"})

    def log_message(self, *_):  # silence default access log
        pass


if __name__ == "__main__":
    log("info", f"starting {SERVICE}", pool_size=POOL_SIZE)
    threading.Thread(target=init_schema, daemon=True).start()
    threading.Thread(target=db_probe, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
    sys.exit(0)
