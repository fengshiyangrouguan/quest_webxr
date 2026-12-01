#!/usr/bin/env python3
"""只读: 连 relay 的 WebSocket, 数相机帧有没有到浏览器这一侧。
不发任何控制指令。
"""
from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import struct
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

URL = sys.argv[1] if len(sys.argv) > 1 else "wss://192.168.40.8:8443/ws"
SECS = float(sys.argv[2]) if len(sys.argv) > 2 else 5.0

use_tls = URL.startswith("wss")
body = URL.split("://", 1)[1]
hostport, _, path = body.partition("/")
host, _, port = hostport.partition(":")
port = int(port or (443 if use_tls else 80))
path = "/" + (path or "ws")

raw = socket.create_connection((host, port), timeout=5)
if use_tls:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    s = ctx.wrap_socket(raw, server_hostname=host)
else:
    s = raw
key = base64.b64encode(os.urandom(16)).decode()
s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
           f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
buf = b""
while b"\r\n\r\n" not in buf:
    buf += s.recv(4096)
head, rest = buf.split(b"\r\n\r\n", 1)
print("握手:", head.split(b"\r\n")[0].decode())

s.settimeout(1.0)
buf = bytearray(rest)
frames = 0
status = 0
bytes_total = 0
per_cam = {}
t0 = time.time()


def need(n):
    while len(buf) < n:
        c = s.recv(65536)
        if not c:
            raise ConnectionError("closed")
        buf.extend(c)


while time.time() - t0 < SECS:
    try:
        need(2)
    except (socket.timeout, ConnectionError):
        continue
    b0, b1 = buf[0], buf[1]
    op = b0 & 0xF
    ln = b1 & 0x7F
    off = 2
    if ln == 126:
        need(4); ln = struct.unpack(">H", bytes(buf[2:4]))[0]; off = 4
    elif ln == 127:
        need(10); ln = struct.unpack(">Q", bytes(buf[2:10]))[0]; off = 10
    try:
        need(off + ln)
    except (socket.timeout, ConnectionError):
        continue
    payload = bytes(buf[off:off + ln])
    del buf[:off + ln]
    if op != 1:
        continue
    try:
        m = json.loads(payload)
    except ValueError:
        continue
    if m.get("type") == "h264":
        frames += 1
        cam = m.get("cam") or "?"
        per_cam[cam] = per_cam.get(cam, 0) + 1
        bytes_total += len(m.get("data") or "") * 3 // 4   # base64 -> 原始字节
    elif m.get("type") == "status":
        status += 1

el = time.time() - t0
print("收到 H.264 分片: %d 条 / %.1fs = %.1f 片/s, 原始共 %.1f KB (%.0f kbps)"
      % (frames, el, frames / el, bytes_total / 1024,
         bytes_total * 8 / el / 1000))
print("按相机:", per_cam)
print("收到 status 消息: %d 条" % status)
print("结论:", "H.264 流到达了浏览器这一侧" if frames > 3 else "没到 —— 问题在 relay/桥接")
s.close()
