#!/usr/bin/env python3
"""to_safe：双臂平滑移动到安全位形（safe）。

语义约定（全项目统一）：
  * to_safe = 回安全位形  -> POSES["safe"] = [0, 0.9, -0.38, 0, 0, 0]
  * reset   = 回零位      -> POSES["zero"] = [0, 0, 0, 0, 0, 0]
    （reset 的脚本入口是 `goto_pose.py zero`）

等价于 `goto_pose.py safe`，只是固定了位形名、默认双臂。
不做故障清除、不做 homing。

用法：
    PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/to_safe.py
    PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/to_safe.py --dry-run
"""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from robot.joint_move import goto_pose  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="to_safe：双臂回到安全位形")
    ap.add_argument("--host", default="x2://127.0.0.1:50051")
    ap.add_argument("--side", choices=("left", "right", "both"), default="both")
    ap.add_argument("--speed", type=float, default=0.60)
    ap.add_argument("--max-step", type=float, default=0.0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    sides = ("left", "right") if args.side == "both" else (args.side,)
    return goto_pose(args.host, "safe", sides=sides, speed=args.speed,
                     dry_run=args.dry_run, max_step=args.max_step or None)


if __name__ == "__main__":
    sys.exit(main())
