"""只读探测：SDK 的 action_data_collection 五路 VR 流是否有数据。
在机器人上跑：
  PYTHONPATH=/home/xr/x2sdk/lib112b python3 tools/dc_probe.py
"""
from __future__ import annotations

import os
import sys
import threading
import time

from x2robot import connect


def one(name, fn, sec=2.0):
    got, err = [], []

    def run():
        try:
            for m in fn(timeout=sec):
                got.append(m)
                if len(got) >= 2:
                    break
        except Exception as exc:
            err.append("%s: %s" % (type(exc).__name__, str(exc)[:160]))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(sec + 0.5)
    print("%-38s n=%d err=%s" % (name, len(got), err[:1]))
    for m in got:
        s = str(m).replace("\n", " ")
        print("    ", s[:420])


def main() -> int:
    robot = connect("x2://127.0.0.1:50051")
    dc = robot.action_data_collection
    print("robot:", getattr(robot, "model", "?"))
    one("get_vr_head_pose_stream", dc.get_vr_head_pose_stream)
    one("get_vr_left_arm_pose_stream", dc.get_vr_left_arm_pose_stream)
    one("get_vr_right_arm_pose_stream", dc.get_vr_right_arm_pose_stream)
    one("get_vr_left_gripper_joint_state_stream",
        dc.get_vr_left_gripper_joint_state_stream)
    one("get_vr_right_gripper_joint_state_stream",
        dc.get_vr_right_gripper_joint_state_stream)
    sys.stdout.flush()
    os._exit(0)          # 后台 gRPC 线程可能还挂着, 直接退


if __name__ == "__main__":
    sys.exit(main())
