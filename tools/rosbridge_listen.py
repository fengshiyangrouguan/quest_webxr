#!/usr/bin/env python3
"""订阅若干非图像话题, 打印前 N 条消息(截断), 用于摸清官方遥操作栈的状态。"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import struct
import sys
import time

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def ws_connect(host, port, timeout=8.0):
    sock = socket.create_connection((host, port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  "Sec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = sock.recv(4096)
        if not c:
            raise RuntimeError("握手断开")
        buf += c
    head, _, rest = buf.partition(b"\r\n\r\n")
    if b"101" not in head.split(b"\r\n")[0]:
        raise RuntimeError(head.split(b"\r\n")[0].decode("latin-1"))
    return sock, rest


def send_text(sock, text):
    data = text.encode()
    mask = os.urandom(4)
    n = len(data)
    head = bytearray([0x81])
    if n < 126:
        head.append(0x80 | n)
    elif n < 65536:
        head.append(0x80 | 126); head += struct.pack(">H", n)
    else:
        head.append(0x80 | 127); head += struct.pack(">Q", n)
    sock.sendall(bytes(head) + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))


class Reader:
    def __init__(self, sock, initial=b""):
        self.sock, self.buf = sock, initial

    def _need(self, n):
        while len(self.buf) < n:
            c = self.sock.recv(1 << 20)
            if not c:
                return False
            self.buf += c
        return True

    def frame(self):
        if not self._need(2):
            return None
        b0, b1 = self.buf[0], self.buf[1]
        op, ln, off = b0 & 0x0F, b1 & 0x7F, 2
        if ln == 126:
            if not self._need(4): return None
            ln, off = struct.unpack(">H", self.buf[2:4])[0], 4
        elif ln == 127:
            if not self._need(10): return None
            ln, off = struct.unpack(">Q", self.buf[2:10])[0], 10
        if not self._need(off + ln):
            return None
        payload = self.buf[off:off + ln]
        self.buf = self.buf[off + ln:]
        return op, payload


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.40.10")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--seconds", type=float, default=8.0)
    p.add_argument("--topics", nargs="+", default=[
        "/teleoperation/master/tele_device_is_bound",
        "/teleoperation/master/camera_status",
        "/teleoperation/master/connection_state",
        "/teleoperation/slave/connection_state",
        "/vr_driver/device_type",
        "/vr_driver/status",
        "/vr_driver/start_control",
        "/teleoperation/slave/system_status",
    ])
    args = p.parse_args()

    sock, rest = ws_connect(args.host, args.port)
    reader = Reader(sock, rest)
    print(f"[+] connected, 订阅 {len(args.topics)} 个话题, 监听 {args.seconds}s\n")
    for i, t in enumerate(args.topics):
        send_text(sock, json.dumps({"op": "subscribe", "id": f"s{i}",
                                    "topic": t, "queue_length": 1}))

    seen = {}
    t0 = time.time()
    sock.settimeout(1.0)
    while time.time() - t0 < args.seconds:
        try:
            f = reader.frame()
        except socket.timeout:
            continue
        if f is None:
            break
        op, payload = f
        if op != 0x1:
            continue
        try:
            msg = json.loads(payload)
        except ValueError:
            continue
        if msg.get("op") != "publish":
            continue
        topic = msg.get("topic")
        if topic not in seen:
            seen[topic] = 0
        if seen[topic] >= 2:
            continue
        seen[topic] += 1
        body = json.dumps(msg.get("msg"), ensure_ascii=False)
        if len(body) > 900:
            body = body[:900] + " …"
        print(f"[{topic}]")
        print("  [OK] 有数据  " + t if seen.get(t) else "  [--] 无数据  " + t)
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
