"""四元数与向量辅助。"""
from __future__ import annotations

import math

from x2robot.geometry_msgs import Point, Pose, Quaternion

from .config import SIDES


def q_mul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def q_from_rotvec(v):
    ang = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if ang < 1e-9:
        return (0.0, 0.0, 0.0, 1.0)
    s = math.sin(ang * 0.5) / ang
    return (v[0] * s, v[1] * s, v[2] * s, math.cos(ang * 0.5))


def q_norm(q):
    n = math.sqrt(sum(c * c for c in q)) or 1.0
    return tuple(c / n for c in q)


def _new_pose():
    pose = Pose()
    pose.position = Point(x=0.0, y=0.0, z=0.0)
    pose.orientation = Quaternion(x=0.0, y=0.0, z=0.0, w=1.0)
    return pose


def _dist(a, b):
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def _sides_of(msg):
    """解析 grab/release 消息里的目标臂: side="both" / sides=[...] / 缺省=双臂。"""
    side = msg.get("side")
    if side == "left" or side == "right":
        return (side,)
    if side == "both":
        return SIDES
    sides = msg.get("sides")
    if isinstance(sides, list):
        return tuple(s for s in sides if s in SIDES)
    return SIDES
