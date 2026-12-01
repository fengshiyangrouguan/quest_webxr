#!/usr/bin/env python3
"""查询 rosbridge 上的消息类型定义, 例如 /left_arm/vr_pose_command/world 的字段。"""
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


def call(sock, reader, service, args, sid, wait=6.0):
    send_text(sock, json.dumps({"op": "call_service", "service": service,
                                "args": args, "id": sid}))
    deadline = time.time() + wait
    while time.time() < deadline:
        try:
            f = reader.frame()
        except socket.timeout:
            continue
        if f is None:
            return None
        op, payload = f
        if op != 0x1:
            continue
        try:
            m = json.loads(payload)
        except ValueError:
            continue
        if m.get("op") == "service_response" or m.get("id") == sid:
            return m
    return None


def flatten_type(defs, type_name, indent=0, seen=None):
    """把 message_details 的扁平结构打印成一棵树。"""
    seen = seen or set()
    if type_name in seen:
        return
    seen.add(type_name)
    entry = defs.get(type_name.split("/")[-1]) or defs.get(type_name)
    if not entry:
        return
    for f in entry.get("fieldnames", []),:
        pass
    names = entry.get("fieldnames", [])
    types = entry.get("fieldtypes", [])
    for n, t in zip(names, types):
        print("  " * indent + f"{n}: {t}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.40.10")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--type", action="append", default=[])
    p.add_argument("--topic", action="append", default=[])
    args = p.parse_args()

    types = args.type or [
        "protocol/msg/CustomPoseStamped",
        "protocol/msg/CameraStatus",
        "protocol/msg/VRControllerStatus",
        "protocol/msg/TeleoperationHeartbeat",
        "protocol/msg/TeleDeviceIsBound",
        "protocol/msg/HeadControlData",
    ]

    sock, rest = ws_connect(args.host, args.port)
    reader = Reader(sock, rest)
    print(f"[+] connected ws://{args.host}:{args.port}\n")

    for i, ty in enumerate(types):
        print(f"=== {ty} ===")
        r = call(sock, reader, "/rosapi/message_details", {"type": ty}, f"m{i}")
        if not r:
            print("  (无响应)\n")
            continue
        vals = r.get("values") or {}
        typedefs = vals.get("typedefs") or []
        if not typedefs:
            print(f"  (空) raw={str(r)[:200]}\n")
            continue
        for td in typedefs:
            print(f"  [{td.get('type')}]")
            names = td.get("fieldnames") or []
            ftypes = td.get("fieldtypes") or []
            for n, t in zip(names, ftypes):
                print(f"    {n:<28} {t}")
        print()

    # 顺便查话题类型与发布者
    if args.topic:
        print("=== topic types ===")
        r = call(sock, reader, "/rosapi/topic_type", {"topic": args.topic}, "tt")
        print(" ", r.get("values") if r else "无响应")
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
