#!/usr/bin/env python3
"""读取机器人状态快照：关节角 / 末端位姿 / 电量。

用法：
    PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/read_state.py
"""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from x2robot import connect  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="只读状态快照")
    ap.add_argument("--host", default="x2://127.0.0.1:50051")
    args = ap.parse_args()

    r = connect(args.host)
    for side in ("left", "right"):
        arm = getattr(r, side + "_arm")
        js = [round(float(x), 4) for x in arm.get_joint_states().position[:6]]
        ep = arm.get_end_pose()
        pose = getattr(ep, "pose", ep)
        p, q = pose.position, pose.orientation
        print("%-5s joints = %s" % (side, js))
        print("      end    = pos(%.4f, %.4f, %.4f) quat(%.4f, %.4f, %.4f, %.4f)"
              % (p.x, p.y, p.z, q.x, q.y, q.z, q.w))

    try:
        info = r.system.get_dynamic_info()
        power = getattr(getattr(info, "power_status", None), "value", "?")
        print("power  = %s %%" % power)
    except Exception as exc:  # noqa: BLE001
        print("power  = 读取失败: %s" % exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
