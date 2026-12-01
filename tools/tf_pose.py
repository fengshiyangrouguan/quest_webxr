#!/usr/bin/env python3
"""读取 TF, 打印坐标系树, 并算出 base_link -> world/map/odom 的变换。

只读。用于确认 /vr/cmd/*_pose_world 里的 "world" 到底指哪个坐标系。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time

import rosapi_query as R


class Q:
    def __init__(self, x, y, z, w):
        self.x, self.y, self.z, self.w = x, y, z, w

    def norm(self):
        n = math.sqrt(self.x ** 2 + self.y ** 2 + self.z ** 2 + self.w ** 2) or 1.0
        return Q(self.x / n, self.y / n, self.z / n, self.w / n)

    def conj(self):
        return Q(-self.x, -self.y, -self.z, self.w)

    def mul(self, o):
        return Q(
            self.w * o.x + self.x * o.w + self.y * o.z - self.z * o.y,
            self.w * o.y - self.x * o.z + self.y * o.w + self.z * o.x,
            self.w * o.z + self.x * o.y - self.y * o.x + self.z * o.w,
            self.w * o.w - self.x * o.x - self.y * o.y - self.z * o.z,
        ).norm()

    def rotate(self, v):
        r = self.mul(Q(v[0], v[1], v[2], 0.0)).mul(self.conj())
        return (r.x, r.y, r.z)


def collect(c, secs):
    """订阅 /tf 与 /tf_static, 返回 {(parent, child): (t, q)}"""
    edges = {}
    for i, t in enumerate(["/tf", "/tf_static"]):
        R.send_text(c.sock, json.dumps({
            "op": "subscribe", "id": "tf%d" % i, "topic": t, "queue_length": 100,
        }))
    c.sock.settimeout(0.05)
    t0 = time.time()
    while time.time() - t0 < secs:
        try:
            f = c.reader.frame()
        except Exception:
            continue
        if not f:
            continue
        op, payload = f
        if op != 0x1:
            continue
        try:
            m = json.loads(payload)
        except ValueError:
            continue
        if m.get("op") != "publish":
            continue
        for tr in (m.get("msg") or {}).get("transforms") or []:
            parent = (tr.get("header") or {}).get("frame_id", "").lstrip("/")
            child = (tr.get("child_frame_id") or "").lstrip("/")
            tf = tr.get("transform") or {}
            p = tf.get("translation") or {}
            r = tf.get("rotation") or {}
            edges[(parent, child)] = (
                (p.get("x", 0.0), p.get("y", 0.0), p.get("z", 0.0)),
                Q(r.get("x", 0.0), r.get("y", 0.0), r.get("z", 0.0), r.get("w", 1.0)).norm(),
            )
    return edges


def compose(edges, chain):
    """chain = [a, b, c] 表示 a<-b<-c, 返回 c 在 a 中的位姿"""
    pos = (0.0, 0.0, 0.0)
    rot = Q(0, 0, 0, 1)
    for parent, child in zip(chain, chain[1:]):
        e = edges.get((parent, child))
        if e is None:
            return None
        t, q = e
        pos = tuple(pos[i] + rot.rotate(t)[i] for i in range(3))
        rot = rot.mul(q)
    return pos, rot


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.31.179")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--seconds", type=float, default=4.0)
    args = p.parse_args()

    c = R.Client(args.host, args.port)
    edges = collect(c, args.seconds)
    c.close()

    print("=== TF 边 (%d 条) ===" % len(edges))
    for (parent, child), (t, q) in sorted(edges.items()):
        print("  %-28s -> %-28s  t=(%.3f, %.3f, %.3f)" % (parent, child, t[0], t[1], t[2]))

    frames = set()
    for a, b in edges:
        frames.add(a)
        frames.add(b)
    print("\n=== 所有坐标系 ===")
    print("  " + ", ".join(sorted(frames)))

    # 找出 base_link 到各个候选 world 帧的路径
    print("\n=== base_link 相对候选 world 帧 ===")
    for w in ("world", "map", "odom", "base_link", "base_footprint"):
        if w not in frames:
            continue
        if w == "base_link":
            print("  %-14s : 同一坐标系 (恒等)" % w)
            continue
        r = compose(edges, [w, "base_link"])
        if r:
            pos, _ = r
            print("  %-14s : base_link 在 %s 中 = (%.3f, %.3f, %.3f)"
                  % (w, w, pos[0], pos[1], pos[2]))
        else:
            print("  %-14s : 无直接链 (可能需要反向或经其它帧)" % w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
