#!/usr/bin/env python3
"""相机中继: 机器人只挂 1 个订阅, PC 转码降分辨率后分发给浏览器。

为什么需要它:
  * rosbridge 是单进程 Python, 每个订阅者都要单独做一次 JPEG->base64。
    一个客户端时三路 30fps 已经接近上限, 第二个客户端就会把事件循环压死
    (实测: 新连接握手都超时)。
  * 直接在浏览器里看 720p 原图, Wi-Fi 要 55 Mbps, 头显解码也是负担。

架构:
    机器人 rosbridge :9090  <-- 唯一订阅者 --  relay.py  --WS-->  浏览器 (可多个)
                                              解码 -> 缩放 -> 重编码

  对浏览器伪装成 rosbridge: 同样的 {op:"subscribe"} / {op:"publish"} 报文,
  所以 camera_stream.js 不用改, 只要把 ws 地址指到本服务。

用法:
    python relay.py --robot 192.168.31.179:9090 --port 8081
    python relay.py --robot 192.168.31.179:9090 --port 8081 --head-w 960 --q 62 --fps 30
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

TOPICS = {
    "head":  "/camera_head_front/color/image_raw/compressed",
    "left":  "/camera1/usb_cam1/image_raw/image_compressed",
    "right": "/camera3/usb_cam3/image_raw/image_compressed",
}
TOPIC2KEY = {v: k for k, v in TOPICS.items()}


# ---------------------------------------------------------------- WS 基础

def ws_accept(key: str) -> str:
    import hashlib
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


def ws_frame(payload: bytes, opcode: int = 0x1, mask: bool = False) -> bytes:
    n = len(payload)
    head = bytearray([0x80 | opcode])
    mbit = 0x80 if mask else 0
    if n < 126:
        head.append(mbit | n)
    elif n < 65536:
        head.append(mbit | 126)
        head += struct.pack(">H", n)
    else:
        head.append(mbit | 127)
        head += struct.pack(">Q", n)
    if mask:
        key = os.urandom(4)
        head += key
        payload = bytes(b ^ key[i & 3] for i, b in enumerate(payload))
    return bytes(head) + payload


class FrameReader:
    def __init__(self, sock: socket.socket, initial: bytes = b""):
        self.sock, self.buf = sock, initial

    def _need(self, n: int) -> bool:
        while len(self.buf) < n:
            try:
                c = self.sock.recv(1 << 20)
            except (socket.timeout, OSError):
                return False
            if not c:
                return False
            self.buf += c
        return True

    def read(self):
        if not self._need(2):
            return None
        b0, b1 = self.buf[0], self.buf[1]
        op, ln, off = b0 & 0x0F, b1 & 0x7F, 2
        if ln == 126:
            if not self._need(4):
                return None
            ln, off = struct.unpack(">H", self.buf[2:4])[0], 4
        elif ln == 127:
            if not self._need(10):
                return None
            ln, off = struct.unpack(">Q", self.buf[2:10])[0], 10
        masked = bool(b1 & 0x80)
        mask = b"\x00\x00\x00\x00"
        if masked:
            if not self._need(off + 4):
                return None
            mask = self.buf[off:off + 4]
            off += 4
        if not self._need(off + ln):
            return None
        payload = bytearray(self.buf[off:off + ln])
        self.buf = self.buf[off + ln:]
        if masked:
            for i in range(len(payload)):
                payload[i] ^= mask[i & 3]
        return op, bytes(payload)


# ---------------------------------------------------------------- 上游: 机器人

class Upstream(threading.Thread):
    """唯一的机器人订阅者。收到帧就丢给对应的 TranscodeWorker。

    上游速率自适应: 链路变差时降低订阅帧率, 变好后逐步升回。
    否则 rosbridge 会在发不出去时排队, 延迟越积越大。
    """

    def __init__(self, host: str, port: int, workers: dict, fps: int,
                 fps_min: int = 4, fps_cap: int = 30):
        super().__init__(daemon=True, name="upstream")
        self.host, self.port = host, port
        self.workers = workers
        self.fps = fps
        self.fps_min = max(1, fps_min)
        self.fps_cap = max(self.fps_min, fps_cap)
        self.stop = threading.Event()
        self.frames_in = 0
        self.reconnects = 0
        self.connected = False
        self._sub_gen = 0
        self._sock: socket.socket | None = None
        self._arrivals = 0
        self._last_adjust = 0.0

    # -- 订阅控制
    def _apply_subscriptions(self, fps: int) -> None:
        sock = self._sock
        if not sock:
            return
        self._sub_gen += 1
        gen = self._sub_gen
        throttle = max(0, int(1000 / fps)) if fps else 0
        try:
            for topic in TOPICS.values():
                sock.sendall(ws_frame(json.dumps({"op": "unsubscribe", "topic": topic}).encode(), mask=True))
            for i, (key_name, topic) in enumerate(TOPICS.items()):
                if key_name not in self.workers:
                    continue
                msg = {"op": "subscribe", "id": "up%d_%d" % (gen, i),
                       "topic": topic, "queue_length": 1}
                if throttle:
                    msg["throttle_rate"] = throttle
                sock.sendall(ws_frame(json.dumps(msg).encode(), mask=True))
        except OSError:
            raise
        print("[upstream] 订阅速率 -> %d fps" % fps, flush=True)

    def _maybe_adjust(self) -> None:
        now = time.time()
        if now - self._last_adjust < 4.0:
            return
        elapsed = now - self._last_adjust
        self._last_adjust = now
        rate = self._arrivals / elapsed
        self._arrivals = 0
        if rate <= 0:
            return
        if rate < self.fps * 0.6 and self.fps > self.fps_min:
            self.fps = max(self.fps_min, int(self.fps * 0.6))
            self._apply_subscriptions(self.fps)
            print("[upstream] 实际 %.1f fps < 目标 %d, 降速" % (rate, self.fps), flush=True)
        elif rate >= self.fps * 0.9 and self.fps < self.fps_cap:
            nxt = min(self.fps_cap, int(self.fps * 1.4) + 1)
            if nxt > self.fps:
                self.fps = nxt
                self._apply_subscriptions(self.fps)
                print("[upstream] 实际 %.1f fps 达标, 提速" % rate, flush=True)

    def run(self):
        while not self.stop.is_set():
            try:
                self._session()
            except Exception as exc:
                print("[upstream] %s" % exc, file=sys.stderr)
            self.connected = False
            if self.stop.is_set():
                break
            self.reconnects += 1
            time.sleep(1.5)

    def _session(self):
        sock = socket.create_connection((self.host, self.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((
            f"GET / HTTP/1.1\r\nHost: {self.host}:{self.port}\r\n"
            f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        sock.settimeout(10)
        buf = b""
        while b"\r\n\r\n" not in buf:
            c = sock.recv(4096)
            if not c:
                raise RuntimeError("握手期间断开")
            buf += c
        head, _, rest = buf.partition(b"\r\n\r\n")
        if b"101" not in head.split(b"\r\n")[0]:
            raise RuntimeError(head.split(b"\r\n")[0].decode("latin-1"))

        self._sock = sock
        self._arrivals = 0
        self._last_adjust = time.time()
        self._apply_subscriptions(self.fps)

        self.connected = True
        print("[upstream] 已连接 %s:%d  订阅 %d 路  fps=%d"
              % (self.host, self.port, len(self.workers), self.fps), flush=True)

        reader = FrameReader(sock, rest)
        sock.settimeout(30)
        try:
            while not self.stop.is_set():
                f = reader.read()
                if f is None:
                    raise RuntimeError("上游断开")
                op, payload = f
                if op != 0x1:
                    continue
                try:
                    m = json.loads(payload)
                except ValueError:
                    continue
                if m.get("op") != "publish":
                    continue
                key_name = TOPIC2KEY.get(m.get("topic"))
                if not key_name:
                    continue
                w = self.workers.get(key_name)
                if not w:
                    continue
                data = (m.get("msg") or {}).get("data")
                if not isinstance(data, str):
                    continue
                w.offer(data)
                self.frames_in += 1
                self._arrivals += 1
                self._maybe_adjust()
        finally:
            self._sock = None


# ---------------------------------------------------------------- 转码

class TranscodeWorker(threading.Thread):
    """latest-only: 解码 -> 缩放 -> 重编码。跟不上就丢, 不排队。"""

    def __init__(self, key: str, width: int, quality: int, out_fps: int):
        super().__init__(daemon=True, name="tc_" + key)
        self.key = key
        self.width = width
        self.quality = quality
        self.out_fps = out_fps
        self._lock = threading.Lock()
        self._pending: str | None = None
        self._event = threading.Event()
        self.stop = threading.Event()

        self.latest: bytes | None = None
        self.seq = 0
        self.in_count = 0
        self.out_count = 0
        self.drop = 0
        self.in_bytes = 0
        self.out_bytes = 0
        self.encode_ms = 0.0
        self._last_emit = 0.0

    def offer(self, b64: str):
        with self._lock:
            if self._pending is not None:
                self.drop += 1
            self._pending = b64
            self.in_count += 1
            self.in_bytes += int(len(b64) * 0.75)
        self._event.set()

    def snapshot(self):
        return self.latest, self.seq

    def run(self):
        while not self.stop.is_set():
            self._event.wait(0.5)
            self._event.clear()
            with self._lock:
                payload, self._pending = self._pending, None
            if payload is None:
                continue

            # 输出限速
            if self.out_fps:
                gap = 1.0 / self.out_fps
                now = time.time()
                if now - self._last_emit < gap:
                    continue
                self._last_emit = now

            t0 = time.perf_counter()
            try:
                raw = base64.b64decode(payload)
                img = Image.open(io.BytesIO(raw))
                img.load()
                if img.mode != "RGB":
                    img = img.convert("RGB")
                w, h = img.size
                if self.width and w > self.width:
                    nh = max(1, round(h * self.width / w))
                    img = img.resize((self.width, nh), Image.Resampling.BILINEAR)
                out = io.BytesIO()
                img.save(out, format="JPEG", quality=self.quality, optimize=False)
                data = out.getvalue()
            except Exception:
                continue

            self.encode_ms = self.encode_ms * 0.8 + (time.perf_counter() - t0) * 1000 * 0.2
            with self._lock:
                self.latest = data
                self.seq += 1
                self.out_count += 1
                self.out_bytes += len(data)


# ---------------------------------------------------------------- WS 服务

CLIENTS: set["Client"] = set()
CLIENTS_LOCK = threading.Lock()


class Client:
    def __init__(self, sock: socket.socket, addr):
        self.sock = sock
        self.addr = addr
        self.lock = threading.Lock()
        self.topics: dict[str, int] = {}       # topic -> throttle_ms
        self.last_seq: dict[str, int] = {}
        self.last_ts: dict[str, float] = {}
        self.alive = True
        self.sent = 0

    def send(self, data: bytes) -> bool:
        try:
            with self.lock:
                self.sock.sendall(data)
            return True
        except OSError:
            self.alive = False
            return False

    def close(self):
        self.alive = False
        try:
            self.sock.close()
        except OSError:
            pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    workers: dict = {}
    server_version = "x2relay/1.0"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() != "websocket":
            body = b"x2 camera relay\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            self.send_error(400)
            return
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", ws_accept(key))
        self.end_headers()
        self.wfile.flush()

        client = Client(self.connection, self.client_address)
        with CLIENTS_LOCK:
            CLIENTS.add(client)
        print("[ws] client %s 接入 (共 %d)" % (self.client_address[0], len(CLIENTS)), flush=True)

        try:
            while client.alive:
                f = self._read_client_frame()
                if f is None:
                    break
                op, payload = f
                if op == 0x8:
                    break
                if op == 0x9:
                    client.send(ws_frame(payload, opcode=0xA))
                    continue
                if op != 0x1:
                    continue
                try:
                    m = json.loads(payload)
                except ValueError:
                    continue
                self._on_client_msg(client, m)
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            client.alive = False
            with CLIENTS_LOCK:
                CLIENTS.discard(client)
            client.close()
            print("[ws] client %s 断开 (共 %d)" % (self.client_address[0], len(CLIENTS)), flush=True)

    def _read_client_frame(self):
        head = self.rfile.read(2)
        if not head or len(head) < 2:
            return None
        b0, b1 = head[0], head[1]
        op, ln = b0 & 0x0F, b1 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self.rfile.read(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self.rfile.read(8))[0]
        mask = self.rfile.read(4) if (b1 & 0x80) else b"\x00\x00\x00\x00"
        payload = bytearray(self.rfile.read(ln))
        for i in range(len(payload)):
            payload[i] ^= mask[i & 3]
        return op, bytes(payload)

    def _on_client_msg(self, client: Client, m: dict):
        op = m.get("op")
        topic = m.get("topic")
        if op == "subscribe" and topic in TOPIC2KEY:
            throttle = int(m.get("throttle_rate") or 0)
            client.topics[topic] = throttle
            client.last_seq.pop(topic, None)
            client.last_ts.pop(topic, None)
            client.send(ws_frame(json.dumps({
                "op": "status", "id": m.get("id"), "msg": "subscribed " + topic,
            }).encode()))
        elif op == "unsubscribe" and topic:
            client.topics.pop(topic, None)


class Broadcaster(threading.Thread):
    def __init__(self, workers: dict):
        super().__init__(daemon=True, name="broadcast")
        self.workers = workers
        self.stop = threading.Event()

    def run(self):
        while not self.stop.is_set():
            time.sleep(0.005)
            now = time.time()
            with CLIENTS_LOCK:
                clients = list(CLIENTS)
            for c in clients:
                if not c.alive:
                    continue
                for topic in list(c.topics.keys()):
                    key_name = TOPIC2KEY.get(topic)
                    w = self.workers.get(key_name)
                    if not w:
                        continue
                    data, seq = w.snapshot()
                    if data is None:
                        continue
                    if c.last_seq.get(topic) == seq:
                        continue
                    throttle = c.topics.get(topic) or 0
                    if throttle and now - c.last_ts.get(topic, 0) < throttle / 1000.0:
                        continue
                    frame = ws_frame(json.dumps({
                        "op": "publish",
                        "topic": topic,
                        "msg": {"format": "jpeg", "data": base64.b64encode(data).decode()},
                    }).encode())
                    if c.send(frame):
                        c.last_seq[topic] = seq
                        c.last_ts[topic] = now
                        c.sent += 1
                    else:
                        break


# ---------------------------------------------------------------- 主程序

def main() -> int:
    p = argparse.ArgumentParser(description="X2 相机中继 (机器人单订阅 -> PC 转码 -> 浏览器)")
    p.add_argument("--robot", default="192.168.31.179:9090")
    p.add_argument("--port", type=int, default=8081, help="给浏览器用的 WS 端口")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--head-w", type=int, default=960, help="头部输出宽度")
    p.add_argument("--arm-w", type=int, default=512, help="手臂输出宽度")
    p.add_argument("--q", type=int, default=62, help="JPEG 质量")
    p.add_argument("--fps", type=int, default=30, help="上游订阅帧率(机器人侧)")
    p.add_argument("--out-fps", type=int, default=30, help="每路输出帧率")
    p.add_argument("--arms", action="store_true", help="同时转发两路手臂")
    p.add_argument("--stats", type=float, default=5.0, help="状态打印间隔秒, 0=关闭")
    args = p.parse_args()

    host, _, port = args.robot.partition(":")
    host = host or "127.0.0.1"
    port = int(port or 9090)

    workers: dict[str, TranscodeWorker] = {}
    w = TranscodeWorker("head", args.head_w, args.q, args.out_fps)
    w.start()
    workers["head"] = w
    if args.arms:
        for key in ("left", "right"):
            w2 = TranscodeWorker(key, args.arm_w, args.q, args.out_fps)
            w2.start()
            workers[key] = w2

    Handler.workers = workers
    up = Upstream(host, port, workers, args.fps)
    up.start()
    Broadcaster(workers).start()

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    print("[relay] ws://%s:%d  head=%dpx q=%d  路径=%s"
          % (args.host, args.port, args.head_w, args.q, "head+arms" if args.arms else "head only"),
          flush=True)

    if args.stats > 0:
        def reporter():
            last = {}
            while True:
                time.sleep(args.stats)
                parts = []
                for k, wk in workers.items():
                    gi = (wk.in_count - last.get(k + "_i", 0)) / args.stats
                    go = (wk.out_count - last.get(k + "_o", 0)) / args.stats
                    last[k + "_i"], last[k + "_o"] = wk.in_count, wk.out_count
                    kb_in = wk.in_bytes / max(1, wk.in_count) / 1024
                    kb_out = (wk.out_bytes / max(1, wk.out_count) / 1024) if wk.out_count else 0
                    parts.append("%s in%.0f out%.0f fps %.0fK->%.0fK enc%.0fms"
                                 % (k, gi, go, kb_in, kb_out, wk.encode_ms))
                with CLIENTS_LOCK:
                    n = len(CLIENTS)
                print("[stat] clients=%d up=%s | %s"
                      % (n, "ok" if up.connected else "DOWN", " | ".join(parts)), flush=True)
        threading.Thread(target=reporter, daemon=True).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[relay] stopped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
