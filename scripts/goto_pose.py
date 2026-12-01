#!/usr/bin/env python3
"""把机械臂平滑移到【命名位形】（默认 safe）。

与「复位」的区别：只动关节，不碰故障码；低风险（限位 + 插值 + 增量上限 + dry-run）。
位形定义在 robot/poses.py（唯一真相源）。

用法：
    PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/goto_pose.py safe
    PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/goto_pose.py zero --side both
    PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/goto_pose.py safe --dry-run
"""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from robot.joint_move import goto_pose  # noqa: E402
from robot.poses import POSES  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="平滑移动到命名位形")
    ap.add_argument("pose", nargs="?", default="safe",
                    help="位形名（%s），默认 safe" % ", ".join(POSES))
    ap.add_argument("--host", default="x2://127.0.0.1:50051")
    ap.add_argument("--side", choices=("left", "right", "both"), default="both")
    ap.add_argument("--speed", type=float, default=0.60,
                    help="峰值关节速度 rad/s（0.6 约 34 度/秒）")
    ap.add_argument("--max-step", type=float, default=0.0,
                    help="单关节位移上限 rad；0=不限制")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    sides = ("left", "right") if args.side == "both" else (args.side,)
    return goto_pose(args.host, args.pose, sides=sides, speed=args.speed,
                     dry_run=args.dry_run, max_step=args.max_step or None)


if __name__ == "__main__":
    sys.exit(main())
