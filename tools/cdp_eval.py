#!/usr/bin/env python3
"""用 CDP 打开页面, 等一会儿, 取表达式结果。用于真实浏览器端到端验证。

用法:
    python cdp_eval.py --url "http://127.0.0.1:8080/cams.html?host=192.168.43.131" \
        --wait 10 --expr "document.getElementById('diag').innerText"
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import cdp_bench as C


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=9222)
    p.add_argument("--url", required=True)
    p.add_argument("--wait", type=float, default=8.0)
    p.add_argument("--expr", required=True)
    args = p.parse_args()

    target = None
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            for t in C.http_json("http://127.0.0.1:%d/json" % args.port):
                if t.get("type") == "page":
                    target = t
                    break
        except Exception:
            pass
        if target:
            break
        time.sleep(0.5)
    if not target:
        print("no CDP page target", file=sys.stderr)
        return 2

    sock, rest = C.ws_connect(target["webSocketDebuggerUrl"])
    reader = C.Reader(sock, rest)

    def call(method, params=None, sid=1):
        C.send_text(sock, json.dumps({"id": sid, "method": method, "params": params or {}}))
        while True:
            f = reader.frame()
            if not f:
                raise RuntimeError("cdp closed")
            op, payload = f
            if op != 1:
                continue
            m = json.loads(payload)
            if m.get("id") == sid:
                return m

    call("Page.enable")
    call("Page.navigate", {"url": args.url})
    time.sleep(args.wait)
    res = call("Runtime.evaluate", {
        "expression": args.expr, "returnByValue": True, "awaitPromise": True,
    }, sid=2)
    r = res.get("result", {}).get("result", {})
    if "value" in r:
        v = r["value"]
        print(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(res, ensure_ascii=False)[:900])
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
