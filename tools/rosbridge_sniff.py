#!/usr/bin/env python3
"""订阅机器人相机话题, 实测帧率/压缩大小/带宽。

用于判断"双目能不能塞进 Quest 浏览器"。
"""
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
    sock.sendall((
        f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ).encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = sock.recv(4096)
        if not c:
            raise RuntimeError("握手期间断开")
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
    p.add_argument("--topics", nargs="+", default=[
        "/camera1/usb_cam1/image_raw/image_compressed",
        "/camera3/usb_cam3/image_raw/image_compressed",
    ])
    p.add_argument("--seconds", type=float, default=6.0)
    p.add_argument("--throttle-ms", type=int, default=0, help="0=不限制, 测试原生帧率")
    p.add_argument("--save", default="", help="把首帧 JPEG 存到该前缀")
    args = p.parse_args()

    sock, rest = ws_connect(args.host, args.port)
    reader = Reader(sock, rest)
    print(f"[+] rosbridge 已连接 ws://{args.host}:{args.port}")

    for i, t in enumerate(args.topics):
        sub = {"op": "subscribe", "id": f"s{i}", "topic": t, "queue_length": 1}
        if args.throttle_ms:
            sub["throttle_rate"] = args.throttle_ms
        send_text(sock, json.dumps(sub))
        print(f"[*] 订阅 {t} (throttle={args.throttle_ms or '无'}ms)")

    stats = {t: {"n": 0, "bytes": 0, "min": 1 << 30, "max": 0, "first": None, "fmt": None}
             for t in args.topics}
    t0 = time.time()
    payload_wire = 0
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
        payload_wire += len(payload)
        try:
            msg = json.loads(payload)
        except ValueError:
            continue
        if msg.get("op") != "publish":
            continue
        topic, m = msg.get("topic"), msg.get("msg") or {}
        if topic not in stats:
            continue
        data = m.get("data")
        if not isinstance(data, str):
            continue
        raw_len = len(base64.b64decode(data, validate=False))
        s = stats[topic]
        s["n"] += 1
        s["bytes"] += raw_len
        s["min"] = min(s["min"], raw_len)
        s["max"] = max(s["max"], raw_len)
        s["fmt"] = m.get("format")
        if s["first"] is None:
            s["first"] = (data, m.get("format"))

    dur = time.time() - t0
    print(f"\n=== 实测 {dur:.1f} 秒 ===")
    total_raw = 0
    for t, s in stats.items():
        if s["n"] == 0:
            print(f"  {t}\n    ✘ 未收到数据")
            continue
        total_raw += s["bytes"]
        fps = s["n"] / dur
        mbps = s["bytes"] * 8 / dur / 1e6
        print(f"  {t}")
        print(f"    帧数={s['n']}  fps={fps:.1f}  格式={s['fmt']}")
        print(f"    JPEG: 平均 {s['bytes']/s['n']/1024:.0f} KB  最小 {s['min']/1024:.0f} KB  最大 {s['max']/1024:.0f} KB")
        print(f"    净码率 ≈ {mbps:.1f} Mbps")

    print(f"\n  JSON+base64 线上流量 ≈ {payload_wire*8/dur/1e6:.1f} Mbps (含 base64 膨胀)")
    if args.save:
        for t, s in stats.items():
            if s["first"]:
                data, fmt = s["first"]
                name = t.strip("/").replace("/", "_")
                ext = "jpg" if (fmt or "").lower() in ("jpeg", "jpg") else "bin"
                path = f"{args.save}_{name}.{ext}"
                with open(path, "wb") as fh:
                    fh.write(base64.b64decode(data))
                print(f"  [saved] {path}")
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
