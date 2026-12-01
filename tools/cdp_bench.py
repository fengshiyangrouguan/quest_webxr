#!/usr/bin/env python3
"""用 CDP(Chrome DevTools Protocol) 驱动真实浏览器跑解码基准。

为什么不用 --dump-dom: 无头模式的虚拟时间会把异步解码"抢跑"掉, 测出的耗时不真实。
这里连 CDP, 在页面里跑真实计时的 async 函数, 拿回结果。

用法:
    python cdp_bench.py --port 9222 --url http://127.0.0.1:8080/bench.html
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
import urllib.request

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

EXPR = r"""
(async () => {
  const out = [];
  const samples = [
    { name: "头部 720p", url: "docs/bench_head_720p.jpg" },
    { name: "手臂 480p", url: "docs/bench_arm_480p.jpg" },
  ];
  const b64 = (u8) => {
    let s = "";
    const C = 0x8000;
    for (let i = 0; i < u8.length; i += C) s += String.fromCharCode.apply(null, u8.subarray(i, i + C));
    return btoa(s);
  };
  const decode = async (payload) => {
    const bin = atob(payload);
    const n = bin.length;
    const bytes = new Uint8Array(n);
    for (let i = 0; i < n; i++) bytes[i] = bin.charCodeAt(i);
    const bmp = await createImageBitmap(new Blob([bytes], { type: "image/jpeg" }));
    bmp.close?.();
  };
  for (const s of samples) {
    const r = await fetch(s.url, { cache: "no-store" });
    const buf = new Uint8Array(await r.arrayBuffer());
    const payload = b64(buf);
    // 预热
    for (let i = 0; i < 3; i++) await decode(payload);
    const times = [];
    const N = 40;
    for (let i = 0; i < N; i++) {
      const t0 = performance.now();
      await decode(payload);
      times.push(performance.now() - t0);
      await new Promise((res) => setTimeout(res, 0));
    }
    times.sort((a, b) => a - b);
    const avg = times.reduce((a, b) => a + b, 0) / times.length;
    out.push({
      name: s.name,
      bytes: buf.length,
      avgMs: +avg.toFixed(2),
      p50Ms: +times[Math.floor(N * 0.5)].toFixed(2),
      p95Ms: +times[Math.floor(N * 0.95)].toFixed(2),
      maxFps: +(1000 / avg).toFixed(0),
    });
  }
  return JSON.stringify(out);
})()
"""


def http_json(url: str):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read().decode())


def ws_connect(ws_url: str):
    # ws://127.0.0.1:9222/devtools/page/XXXX
    assert ws_url.startswith("ws://")
    rest = ws_url[5:]
    hostport, _, path = rest.partition("/")
    host, _, port = hostport.partition(":")
    sock = socket.create_connection((host, int(port or 80)), timeout=10)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((
        f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = sock.recv(4096)
        if not c:
            raise RuntimeError("CDP 握手断开")
        buf += c
    head, _, restb = buf.partition(b"\r\n\r\n")
    if b"101" not in head.split(b"\r\n")[0]:
        raise RuntimeError(head.split(b"\r\n")[0].decode("latin-1"))
    return sock, restb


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
    p.add_argument("--port", type=int, default=9222)
    p.add_argument("--url", default="http://127.0.0.1:8080/bench.html")
    args = p.parse_args()

    # 找一个 page target
    deadline = time.time() + 20
    target = None
    while time.time() < deadline:
        try:
            for t in http_json(f"http://127.0.0.1:{args.port}/json"):
                if t.get("type") == "page":
                    target = t
                    break
            if target:
                break
        except Exception:
            pass
        time.sleep(0.5)
    if not target:
        print("找不到 CDP page target", file=sys.stderr)
        return 2

    sock, rest = ws_connect(target["webSocketDebuggerUrl"])
    reader = Reader(sock, rest)

    def call(method, params=None, sid=1):
        send_text(sock, json.dumps({"id": sid, "method": method, "params": params or {}}))
        while True:
            f = reader.frame()
            if not f:
                raise RuntimeError("CDP 连接关闭")
            op, payload = f
            if op != 0x1:
                continue
            m = json.loads(payload)
            if m.get("id") == sid:
                return m

    call("Page.enable")
    call("Page.navigate", {"url": args.url})
    time.sleep(2.5)

    res = call("Runtime.evaluate", {
        "expression": EXPR, "awaitPromise": True, "returnByValue": True,
    }, sid=2)
    value = res.get("result", {}).get("result", {}).get("value")
    if not value:
        print(json.dumps(res, ensure_ascii=False)[:800], file=sys.stderr)
        return 1

    rows = json.loads(value)
    print(f"{'样本':<10} {'JPEG':>8} {'平均':>9} {'p50':>9} {'p95':>9} {'上限':>8}")
    for r in rows:
        print(f"{r['name']:<10} {r['bytes']/1024:>7.0f}K {r['avgMs']:>8.2f}ms "
              f"{r['p50Ms']:>8.2f}ms {r['p95Ms']:>8.2f}ms {r['maxFps']:>7.0f}fps")
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
