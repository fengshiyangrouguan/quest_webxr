#!/usr/bin/env python3
"""取任意话题的首条消息 (JSON), 输出强制 ASCII, 避免控制台编码问题。"""
from __future__ import annotations

import argparse
import json
import sys
import time

import rosapi_query as R


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.43.131")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--seconds", type=float, default=6.0)
    p.add_argument("--topics", nargs="+", required=True)
    args = p.parse_args()

    c = R.Client(args.host, args.port)
    for i, t in enumerate(args.topics):
        R.send_text(c.sock, json.dumps({
            "op": "subscribe", "id": f"s{i}", "topic": t, "queue_length": 1,
        }))
    print("[+] subscribed %d topics" % len(args.topics))

    got = {}
    counts = {t: 0 for t in args.topics}
    t0 = time.time()
    c.sock.settimeout(1.0)
    while time.time() - t0 < args.seconds and len(got) < len(args.topics):
        try:
            f = c.reader.frame()
        except Exception:
            continue
        if not f:
            break
        op, payload = f
        if op != 1:
            continue
        try:
            m = json.loads(payload)
        except ValueError:
            continue
        if m.get("op") != "publish":
            continue
        topic = m.get("topic")
        if topic not in counts:
            continue
        counts[topic] += 1
        if topic not in got:
            got[topic] = m.get("msg")

    for t in args.topics:
        print("")
        print("[%s]  count=%d" % (t, counts[t]))
        if t in got:
            body = json.dumps(got[t], ensure_ascii=True)
            print("  " + (body[:600] + (" ..." if len(body) > 600 else "")))
        else:
            print("  (no message)")
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
