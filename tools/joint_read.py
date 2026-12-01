#!/usr/bin/env python3
"""只读: 从 /joint_states 读双臂关节角, 按名字输出。

不发任何运动指令, 不切换任何模式。用于故障后确认位形。
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import rosapi_query as R

TOPIC = "/joint_states"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.40.10")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--seconds", type=float, default=5.0)
    p.add_argument("--topic", default=TOPIC)
    p.add_argument("--joint", default="joint2", help="只对比某个关节, 空=全部")
    args = p.parse_args()

    topic = args.topic
    c = R.Client(args.host, args.port)
    R.send_text(c.sock, json.dumps({"op": "subscribe", "id": "j1",
                                    "topic": topic, "queue_length": 1}))
    print("[+] 订阅 %s" % topic)

    msg = None
    t0 = time.time()
    c.sock.settimeout(0.2)
    while time.time() - t0 < args.seconds:
        try:
            f = c.reader.frame()
        except Exception:
            continue
        if not f:
            continue
        op, payload = f
        if op != 1:
            continue
        try:
            m = json.loads(payload)
        except ValueError:
            continue
        if m.get("op") == "publish" and m.get("topic") == topic:
            msg = m.get("msg")
            break
    c.close()

    if not msg:
        print("没收到 /joint_states")
        return 2

    names = msg.get("name") or []
    pos = msg.get("position") or []
    vel = msg.get("velocity") or []
    eff = msg.get("effort") or []
    print("共 %d 个关节\n" % len(names))
    for side in ("left", "right"):
        rows = [(i, n) for i, n in enumerate(names) if n.startswith(side)]
        print("=== %s ===" % side)
        for i, n in rows:
            print("  %-22s pos=%8.4f  vel=%8.4f  eff=%8.3f"
                  % (n, pos[i] if i < len(pos) else 0.0,
                     vel[i] if i < len(vel) else 0.0,
                     eff[i] if i < len(eff) else 0.0))
        print("")
    return 0


if __name__ == "__main__":
    sys.exit(main())
