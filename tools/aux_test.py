#!/usr/bin/env python3
"""逐项验证外围子系统: 夹爪 / 头部 / 升降 / 底盘 / 复位。

保守值: 底盘 0.05m/s 0.3s (约 15mm), 升降只动 8cm。
"""
from __future__ import annotations

import json
import socket
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HOST = "192.168.40.10"
PORT = 9200


class Cli:
    def __init__(self):
        self.s = socket.create_connection((HOST, PORT), timeout=3)
        self.s.settimeout(0.2)
        self.buf = b""
        self.last = {}

    def send(self, obj):
        self.s.sendall((json.dumps(obj) + "\n").encode())

    def pump(self, sec=0.4):
        t0 = time.time()
        while time.time() - t0 < sec:
            try:
                chunk = self.s.recv(8192)
            except socket.timeout:
                continue
            if not chunk:
                return
            self.buf += chunk
            while b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("type") == "status":
                    self.last = m

    def show(self, tag):
        a = self.last.get("aux") or {}
        ac = self.last.get("aux_actual") or {}
        print("  %-14s cmd grip=%-16s head=%s lift=%s | 实际 grip=%s head=%s lift=%s"
              % (tag, a.get("grip"), a.get("head"), a.get("lift"),
                 ac.get("grip"), ac.get("head"), ac.get("lift")))


def main() -> int:
    c = Cli()
    print("[+] 已连接")
    c.pump(1.0)
    c.show("初始")

    print("\n[1] 夹爪 left 0.8")
    c.send({"type": "gripper", "left": 0.8})
    c.pump(1.2); c.show("cmd 0.8")
    print("[1b] 夹爪 left 0.0")
    c.send({"type": "gripper", "left": 0.0})
    c.pump(1.2); c.show("cmd 0.0")

    print("\n[2] 头部 yaw=20 pitch=10")
    c.send({"type": "head", "pitch": 10, "yaw": 20})
    c.pump(1.4); c.show("head 20/10")
    print("[2b] 头部回 0/0")
    c.send({"type": "head", "pitch": 0, "yaw": 0})
    c.pump(1.4); c.show("head 0/0")

    print("\n[3] 升降 0.70 (当前约 0.78)")
    c.send({"type": "lift", "pos": 0.70})
    c.pump(2.5); c.show("lift 0.70")

    print("\n[4] 底盘 前进 0.05m/s 0.3s")
    for _ in range(6):
        c.send({"type": "chassis", "vx": 0.05, "vyaw": 0.0})
        time.sleep(0.05)
    c.pump(0.6); c.show("chassis 后")
    c.send({"type": "chassis", "vx": 0.0, "vyaw": 0.0})
    c.pump(1.0)

    print("\n[5] 复位")
    c.send({"type": "reset"})
    for i in range(12):
        c.pump(0.5)
        c.show("reset t=%.1fs" % ((i + 1) * 0.5))
        if not (c.last.get("aux") or {}).get("resetting"):
            break
    c.pump(2.0)
    c.show("复位后")
    j = c.last.get("joints") or {}
    print("  关节 L=%s" % (j.get("left"),))
    print("  关节 R=%s" % (j.get("right"),))
    c.s.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
