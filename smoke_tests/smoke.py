"""Smoke tests: quick 'does the basic product work?' checks, run INSIDE each silo.

Runs as a Kubernetes Job in the silo's namespace and calls the app through its
Service (http://app), the same path real traffic takes.
Standard library only. Prints one JSON line per check. Exit code 0 = gate PASS.

Safe test data: everything it creates is prefixed '__smoke__' so it can be
identified and filtered (real systems often use a dedicated synthetic account).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", "http://app")
EXPECT_VERSION = os.environ["EXPECT_VERSION"]
EXPECT_TENANT = os.environ["EXPECT_TENANT"]


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or "null")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200]


results = []


ATTEMPTS = 3


def check(name, fn):
    """Retry ONLY transient errors (timeouts, connection drops) with backoff.
    A wrong answer (bad version, HTTP 500) fails immediately: retrying would hide real bugs."""
    t0 = time.monotonic()
    for attempt in range(1, ATTEMPTS + 1):
        try:
            ok, detail = fn()
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
            if attempt < ATTEMPTS:
                time.sleep(attempt)          # backoff: 1s, then 2s
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
            break
    results.append(ok)
    print(json.dumps({"check": name, "pass": ok, "attempts": attempt,
                      "ms": int((time.monotonic() - t0) * 1000), "detail": detail}), flush=True)


def readiness():
    code, body = call("GET", "/readyz")
    return code == 200, f"HTTP {code}"


def version_and_tenant():
    code, body = call("GET", "/version")
    ok = code == 200 and body.get("version") == EXPECT_VERSION and body.get("tenant") == EXPECT_TENANT
    return ok, f"got {body}, want version={EXPECT_VERSION} tenant={EXPECT_TENANT}"


created = {}


def create_order():
    code, body = call("POST", "/orders", {"item": f"__smoke__{int(time.time())}"})
    created.update(body if isinstance(body, dict) else {})
    return code == 201, f"HTTP {code} {body}"


def order_is_listed():
    code, body = call("GET", "/orders")
    return code == 200 and any(o["id"] == created.get("id") for o in body), f"HTTP {code}"


def order_count():
    code, body = call("GET", "/orders/count")
    return code == 200 and isinstance(body, dict) and body.get("count", 0) >= 1, f"HTTP {code} {body}"


check("readiness", readiness)
check("version_and_tenant", version_and_tenant)
check("create_order", create_order)
check("order_is_listed", order_is_listed)
check("order_count", order_count)

sys.exit(0 if all(results) else 1)
