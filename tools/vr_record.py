#!/usr/bin/env python3
"""录制官方 VR 遥操作的输入面, 用于反推精确语义。

用途: 启动官方 Pico 遥操作并操作 ~30 秒, 本工具把 VR 驱动发布的全部命令
      原样写入 JSONL, 并统计帧号/坐标系/数值范围/触发时机。之后我们的
      WebXR 客户端就可以照抄这些约定, 而不是猜。

录制内容 (只订阅, 全程不改动机器人):
    /vr/cmd/{left,right,head}_pose_world     geometry_msgs/PoseStamped
    /vr/cmd/{left,right,head}_pose_related   geometry_msgs/PoseStamped
    /joy_trigger/state/{left,right}          protocol/JoyTriggerState
    /vr/body_tracking/pelvis_pose            geometry_msgs/PoseStamped
    /vr_driver/{status,start_control,device_type}
    /teleoperation/master/connection_state
    /teleoperation/slave/mode_controller_enabled_status

用法:
    python vr_record.py                    # 录 30 秒到 vr_capture_<ts>.jsonl
    python vr_record.py --seconds 60
    python vr_record.py --summary-only     # 不写盘, 只打印统计
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import os
import socket
import struct
import sys
import time
from collections import defaultdict

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

TOPICS = [
    "/vr/cmd/left_pose_world",
    "/vr/cmd/right_pose_world",
    "/vr/cmd/head_pose_world",
    "/vr/cmd/left_pose_related",
    "/vr/cmd/right_pose_related",
    "/vr/cmd/head_pose_related",
    "/joy_trigger/state/left",
    "/joy_trigger/state/right",
    "/vr/body_tracking/pelvis_pose",
    "/vr_driver/status",
    "/vr_driver/start_control",
    "/vr_driver/device_type",
    "/teleoperation/master/connection_state",
    "/teleoperation/slave/mode_controller_enabled_status",
]


def ws_connect(host, port, timeout=8.0, path="/"):
    sock = socket.create_connection((host, port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  "Sec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = sock.recv(4096)
        if not c:
            raise RuntimeError("握手期间连接关闭")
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


def quat_angle_deg(q):
    if not q:
        return 0.0
    w = max(-1.0, min(1.0, float(q.get("w", 1.0))))
    return math.degrees(2 * math.acos(abs(w)))


class Stats:
    def __init__(self):
        self.count = defaultdict(int)
        self.first = {}
        self.last = {}
        self.frames = defaultdict(set)
        self.pos_min = {}
        self.pos_max = {}
        self.ang_max = defaultdict(float)
        self.t0 = time.time()
        self.last_t = {}

    def add(self, topic, msg, now):
        self.count[topic] += 1
        if topic not in self.first:
            self.first[topic] = msg
        self.last[topic] = msg
        self.last_t[topic] = now
        pose = None
        if isinstance(msg, dict):
            if "pose" in msg and isinstance(msg["pose"], dict):
                pose = msg["pose"]
            elif "position" in msg and "orientation" in msg:
                pose = msg
        if pose and isinstance(pose.get("position"), dict):
            p = pose["position"]
            if topic not in self.pos_min:
                self.pos_min[topic] = [p.get("x", 0), p.get("y", 0), p.get("z", 0)]
                self.pos_max[topic] = [p.get("x", 0), p.get("y", 0), p.get("z", 0)]
            else:
                for i, k in enumerate("xyz"):
                    self.pos_min[topic][i] = min(self.pos_min[topic][i], p.get(k, 0))
                    self.pos_max[topic][i] = max(self.pos_max[topic][i], p.get(k, 0))
            self.ang_max[topic] = max(self.ang_max[topic], quat_angle_deg(pose.get("orientation")))
        if isinstance(msg, dict) and isinstance(msg.get("header"), dict):
            fid = msg["header"].get("frame_id")
            if fid:
                self.frames[topic].add(fid)

    def report(self, elapsed):
        print("\n" + "=" * 78)
        print(f"录制约 {elapsed:.1f}s 的统计")
        print("=" * 78)
        for t in sorted(self.count):
            n = self.count[t]
            hz = n / elapsed if elapsed else 0
            print(f"\n{t}")
            print(f"  条数={n}  平均 {hz:.1f} Hz")
            if self.frames.get(t):
                print(f"  frame_id = {sorted(self.frames[t])}")
            if t in self.pos_min:
                mn, mx = self.pos_min[t], self.pos_max[t]
                rng = [round(mx[i] - mn[i], 4) for i in range(3)]
                print(f"  position min = {[round(v,4) for v in mn]}")
                print(f"  position max = {[round(v,4) for v in mx]}")
                print(f"    运动范围   = {rng} m")
            if self.ang_max.get(t):
                print(f"  最大旋转角  = {self.ang_max[t]:.1f}°")
            print(f"  首帧 = {json.dumps(self.first[t], ensure_ascii=False)[:240]}")
            print(f"  末帧 = {json.dumps(self.last[t], ensure_ascii=False)[:240]}")
        missing = [t for t in TOPICS if t not in self.count]
        if missing:
            print("\n[!] 这些话题没有数据(可能需要先启动官方 VR 接管):")
            for t in missing:
                print(f"    {t}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.40.10")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--seconds", type=float, default=30.0)
    p.add_argument("--out", default="")
    p.add_argument("--summary-only", action="store_true")
    args = p.parse_args()

    sock, rest = ws_connect(args.host, args.port)
    reader = Reader(sock, rest)
    print(f"[+] rosbridge 已连接 ws://{args.host}:{args.port}")
    print(f"[*] 订阅 {len(TOPICS)} 个话题, 录制 {args.seconds}s")
    print("[i] 现在请启动官方 Pico 遥操作并做几个动作(抬手/平移/转腕/开合夹爪)")

    for i, t in enumerate(TOPICS):
        send_text(sock, json.dumps({"op": "subscribe", "id": f"s{i}",
                                    "topic": t, "queue_length": 1}))

    fh = None
    if not args.summary_only:
        out = args.out or f"vr_capture_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
        fh = open(out, "w", encoding="utf-8")
        print(f"[+] 写入 {os.path.abspath(out)}")

    stats = Stats()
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
            m = json.loads(payload)
        except ValueError:
            continue
        if m.get("op") != "publish":
            continue
        topic = m.get("topic")
        if topic not in TOPICS:
            continue
        now = time.time()
        msg = m.get("msg")
        stats.add(topic, msg, now)
        if fh:
            fh.write(json.dumps({"t": round(now - t0, 6), "topic": topic, "msg": msg},
                                ensure_ascii=False) + "\n")

    if fh:
        fh.close()
    stats.report(time.time() - t0)
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
