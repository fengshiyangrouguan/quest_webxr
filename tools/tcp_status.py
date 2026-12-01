#!/usr/bin/env python3
"""直连 servo_bridge 的 TCP 口, 只读状态行 (不发任何速度指令)。

用于观察 aim / dev / cmd 而不干扰正在运行的桥接。

用法:
    python tools/tcp_status.py --host 192.168.40.10 --port 9200 --seconds 10
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.40.10")
    ap.add_argument("--port", type=int, default=9200)
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--raw", action="store_true")
    ap.add_argument("--quiet", action="store_true",
                    help="只在有指令或右臂偏移变化时打印")
    args = ap.parse_args()

    s = socket.create_connection((args.host, args.port), timeout=3.0)
    s.settimeout(0.3)
    print("[+] 已连接 %s:%d (只读)" % (args.host, args.port))
    buf = b""
    t0 = time.time()
    n = 0
    try:
        while time.time() - t0 < args.seconds:
            try:
                chunk = s.recv(8192)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("type") != "status":
                    continue
                n += 1
                if args.raw:
                    print(json.dumps(m, ensure_ascii=False))
                    continue
                dev = m.get("dev") or {}
                aim = m.get("aim") or {}
                dr = dev.get("right") or 0
                dl = dev.get("left") or 0
                busy = (m.get("cmd_mm_s") or 0) > 0 or (m.get("cmd_r_mm_s") or 0) > 0
                if args.quiet and not busy and dr < 3 and dl < 3:
                    continue
                print("t=%4.1fs %s servo=%s cmd L=%s R=%s | dev L=%s R=%s | "
                      "aimL=%s aimR=%s%s"
                      % (time.time() - t0,
                         "[STALE]" if m.get("stale") else "       ",
                         m.get("servo_hz"), m.get("cmd_mm_s"),
                         m.get("cmd_r_mm_s"), dev.get("left"), dev.get("right"),
                         aim.get("left"), aim.get("right"),
                         ("  ABORT=" + str(m.get("abort"))) if m.get("abort") else ""))
    finally:
        s.close()
    print("\n共 %d 条状态" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
