#!/usr/bin/env python3
"""CDP 截图: 打开页面, 等一会儿, 截图存盘。"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time

import cdp_bench as C


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=9222)
    p.add_argument("--url", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--wait", type=float, default=10.0)
    args = p.parse_args()

    target = None
    for t in C.http_json("http://127.0.0.1:%d/json" % args.port):
        if t.get("type") == "page":
            target = t
            break
    if not target:
        print("no page target", file=sys.stderr)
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
    call("Emulation.setDeviceMetricsOverride", {
        "width": 1600, "height": 900, "deviceScaleFactor": 1, "mobile": False,
    })
    call("Page.navigate", {"url": args.url})
    time.sleep(args.wait)
    res = call("Page.captureScreenshot", {"format": "png"}, sid=2)
    data = res.get("result", {}).get("data")
    if not data:
        print(json.dumps(res, ensure_ascii=False)[:400], file=sys.stderr)
        return 1
    with open(args.out, "wb") as fh:
        fh.write(base64.b64decode(data))
    print("saved %s (%d bytes)" % (args.out, len(base64.b64decode(data))))
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
