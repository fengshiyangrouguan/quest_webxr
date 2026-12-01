#!/usr/bin/env python3
"""rosapi 查询工具: 节点 / 话题的发布者与订阅者 / 消息类型。

只读, 不动机器人。

用法:
    python rosapi_query.py nodes
    python rosapi_query.py who --topics /left_arm/vr_pose_command/world /vr_driver/start_control
    python rosapi_query.py node --name /vr_driver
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


class Client:
    def __init__(self, host, port):
        self.sock, rest = ws_connect(host, port)
        self.reader = Reader(self.sock, rest)
        self.n = 0

    def call(self, service, args=None, wait=6.0):
        self.n += 1
        sid = f"c{self.n}"
        send_text(self.sock, json.dumps({"op": "call_service", "service": service,
                                         "args": args or {}, "id": sid}))
        deadline = time.time() + wait
        while time.time() < deadline:
            try:
                f = self.reader.frame()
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
            if m.get("op") == "service_response" and m.get("id") == sid:
                if not m.get("result", True):
                    return {"__error__": m.get("values")}
                return m.get("values") or {}
        return None

    def close(self):
        self.sock.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["nodes", "who", "node", "params"])
    p.add_argument("--host", default="192.168.40.10")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--topics", nargs="*", default=[])
    p.add_argument("--name", default="")
    args = p.parse_args()

    c = Client(args.host, args.port)

    if args.cmd == "nodes":
        r = c.call("/rosapi/nodes") or {}
        nodes = r.get("nodes") or []
        print(f"共 {len(nodes)} 个节点:")
        for n in sorted(nodes):
            print(f"  {n}")

    elif args.cmd == "who":
        for t in args.topics:
            ty = c.call("/rosapi/topic_type", {"topic": t}) or {}
            pubs = c.call("/rosapi/publishers", {"topic": t}) or {}
            subs = c.call("/rosapi/subscribers", {"topic": t}) or {}
            print(f"\n=== {t}")
            print(f"  type        : {ty.get('type') or ty.get('topic_type') or ty}")
            print(f"  publishers  : {pubs.get('publishers')}")
            print(f"  subscribers : {subs.get('subscribers')}")

    elif args.cmd == "node":
        if not args.name:
            print("需要 --name"); return 1
        d = c.call("/rosapi/node_details", {"node": args.name}) or {}
        print(f"=== {args.name}")
        print(f"  subscribes : {d.get('subscribing')}")
        print(f"  publishes  : {d.get('publishing')}")
        print(f"  services   : {d.get('services')}")

    elif args.cmd == "params":
        r = c.call("/rosapi/get_param_names") or {}
        names = r.get("names") or []
        print(f"共 {len(names)} 个参数")
        for n in sorted(names):
            if any(k in n.lower() for k in ("vr", "teleop", "arm", "control", "rate", "limit")):
                print(f"  {n}")

    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
