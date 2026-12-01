#!/usr/bin/env python3
"""rosbridge 探测: 列出机器人 ROS 话题树, 重点找相机。

机器人 192.168.40.10:9090 跑的是 rosbridge_suite (WebUI 用 roslib.js + CBOR 连它),
所以浏览器/本机都能直接访问 ROS 话题, 不需要 x2robot SDK。

用法:
    python rosbridge_probe.py --host 192.168.40.10 --port 9090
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


def ws_connect(host: str, port: int, path: str = "/", timeout: float = 6.0):
    sock = socket.create_connection((host, port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("连接在握手阶段关闭")
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    status = head.split(b"\r\n")[0].decode("latin-1")
    if "101" not in status:
        raise RuntimeError(f"握手失败: {status}")
    return sock, rest


def send_text(sock, text: str) -> None:
    data = text.encode()
    mask = os.urandom(4)
    n = len(data)
    head = bytearray([0x81])
    if n < 126:
        head.append(0x80 | n)
    elif n < 65536:
        head.append(0x80 | 126)
        head += struct.pack(">H", n)
    else:
        head.append(0x80 | 127)
        head += struct.pack(">Q", n)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    sock.sendall(bytes(head) + mask + masked)


class Reader:
    """带缓冲的帧读取器。"""

    def __init__(self, sock, initial: bytes = b"") -> None:
        self.sock = sock
        self.buf = initial

    def _need(self, n: int) -> bool:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                return False
            self.buf += chunk
        return True

    def frame(self):
        if not self._need(2):
            return None
        b0, b1 = self.buf[0], self.buf[1]
        opcode = b0 & 0x0F
        ln = b1 & 0x7F
        off = 2
        if ln == 126:
            if not self._need(4):
                return None
            ln = struct.unpack(">H", self.buf[2:4])[0]
            off = 4
        elif ln == 127:
            if not self._need(10):
                return None
            ln = struct.unpack(">Q", self.buf[2:10])[0]
            off = 10
        if not self._need(off + ln):
            return None
        payload = self.buf[off:off + ln]
        self.buf = self.buf[off + ln:]
        return opcode, payload


def call_service(sock, reader, service: str, args=None, sid: str = "1", wait: float = 5.0):
    send_text(sock, json.dumps({
        "op": "call_service", "service": service, "args": args or {}, "id": sid,
    }))
    deadline = time.time() + wait
    while time.time() < deadline:
        f = reader.frame()
        if f is None:
            return None
        opcode, payload = f
        if opcode != 0x1:
            continue
        try:
            msg = json.loads(payload)
        except ValueError:
            continue
        if msg.get("id") == sid or msg.get("op") == "service_response":
            return msg
    return None


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.40.10")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--filter", default="camera|image|stereo|compressed|depth|video|eye|wrist")
    args = p.parse_args()

    print(f"[*] 连接 ws://{args.host}:{args.port}")
    sock, rest = ws_connect(args.host, args.port)
    reader = Reader(sock, rest)
    print("[+] 握手成功")

    resp = call_service(sock, reader, "/rosapi/topics", sid="t1")
    if not resp:
        print("[-] /rosapi/topics 无响应, 尝试 /rosapi/nodes")
        resp = call_service(sock, reader, "/rosapi/nodes", sid="t2")

    if not resp:
        print("[-] 拿不到话题列表")
        return 1

    vals = resp.get("values") or {}
    topics = vals.get("topics") or []
    types = vals.get("types") or []
    print(f"\n[+] 共 {len(topics)} 个话题")

    import re
    pat = re.compile(args.filter, re.I)
    hits = [(t, ty) for t, ty in zip(topics, types) if pat.search(t) or pat.search(ty)]
    print(f"[+] 相机相关 {len(hits)} 个:\n")
    for t, ty in sorted(hits):
        print(f"    {t:<60} {ty}")

    print("\n[i] 全部 sensor_msgs/Image 或 CompressedImage 话题:")
    for t, ty in sorted(zip(topics, types)):
        if "Image" in ty:
            print(f"    {t:<60} {ty}")

    with open("ros_topics.json", "w", encoding="utf-8") as f:
        json.dump({"topics": topics, "types": types}, f, ensure_ascii=False, indent=2)
    print("\n[+] 全部话题已写入 ros_topics.json")
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
