"""状态字典 / 状态行。"""
from __future__ import annotations

import math

from .config import GRIPPER_MAX, LIFT_MAX, SAFE_JOINTS, SIDES
from .math3d import _dist


class StatusMixin:


    def status_dict(self):
        meas = self._snapshot()
        with self.meas_lock:
            joints = dict(self.joints)
        with self.lock:
            dp = {s: tuple(self.dp[s]) for s in SIDES}
            grabbed = {s: self.grab[s] is not None for s in SIDES}
            wrist = dict(self.wrist_offset)
        dev = {s: round(_dist(meas[s][0], self.home[s][0]) * 1000, 1)
               for s in SIDES if s in meas}
        # 位置模式: 这里报的是【手部增量位移】(mm), 不是速度。
        # 速度已经交给控制器自己规划, 桥接不再有速度指令。
        dpl = math.sqrt(sum(c * c for c in dp["left"]))
        dpr = math.sqrt(sum(c * c for c in dp["right"]))
        return {
            "servo_hz": round(self.servo_rate),
            "read_hz": round(self.read_rate),
            "aux_hz": round(self.aux_rate),
            "chassis_hz": round(self.chassis_rate),
            "grip_hz": round(self.grip_rate),
            "mode": "pos",
            "grabbed": grabbed,
            "dp_mm": {"left": round(dpl * 1000, 1), "right": round(dpr * 1000, 1)},
            "cmd_mm_s": round(dpl * 1000),
            "cmd_r_mm_s": round(dpr * 1000),
            "aim": {s: [round(c * 1000, 1) for c in self.aim[s][:3]]
                    for s in SIDES},
            "ok": {s: self.ok[s] for s in SIDES},
            "fail": {s: self.fail[s] for s in SIDES},
            "act_mm_s": round(self.act_speed["left"] * 1000),
            "dev": dev,
            "max_dev_mm": round(self.max_dev * 1000, 1),
            "stale": bool(self.stale),
            "abort": self.abort_reason,
            "sent": self.sent,
            "aux": {
                "grip": {s: round(self.grip[s], 3) for s in SIDES},
                "head": [round(c, 3) for c in self.head],
                "lift": round(self.lift, 3) if self.lift is not None else None,
                "chassis": [round(c, 3) for c in self.chassis],
                "resetting": self.resetting,
                "move_tag": self.move_tag,
                "pose_moves": self.pose_moves,
                "arm_lock": self.arm_lock,
                "wrist": {s: round(wrist.get(s, 0.0), 4) for s in SIDES},
                "grip_max": GRIPPER_MAX,
                "lift_max": LIFT_MAX,
                "safe_joints": SAFE_JOINTS,
            },
            "aux_actual": self.aux_actual,
            "joints": {s: [round(x, 4) for x in joints.get(s, (0,) * 6)]
                       for s in SIDES},
        }

    def status_line(self):
        d = self.status_dict()
        dev = d["dev"]
        return ("%sservo=%4.0fHz  dp L=%3.0f R=%3.0f mm  "
                "dev L=%5.1f R=%5.1f mm  ok L=%d R=%d  fail L=%d R=%d"
                % ("[STALE] " if d["stale"] else "", d["servo_hz"],
                   d["cmd_mm_s"], d["cmd_r_mm_s"], dev["left"], dev["right"],
                   d["ok"]["left"], d["ok"]["right"],
                   d["fail"]["left"], d["fail"]["right"]))
