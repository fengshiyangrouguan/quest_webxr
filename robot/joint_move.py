#!/usr/bin/env python3
"""关节空间平滑移动 —— 库 + CLI。

为什么必须插值
--------------
`set_joint_positions` 是「直接过去」的：一次性下发大角度差会全速甩过去，正确做法是以固定频率连续下发插值目标

速度规划
--------
smoothstep  s(t) = 0.5 - 0.5*cos(pi*t/T)，峰值速度 = (pi/2)*总位移/T
给定 speed 时   T = (pi/2)*最大关节位移/speed
这样峰值不超过 speed，且起停无冲击。

被谁复用
--------
* `robot/bridge/reset.py` 的 `[reset]`（回 zero）/ `[to_safe]`（回 safe）
* `scripts/goto_pose.py` / `scripts/to_safe.py`

用法（模块入口）
--------
    python3 -m robot.joint_move --pose safe --dry-run
    python3 -m robot.joint_move --target 0,0.9,-0.38,0,0,0 --speed 0.3
"""
from __future__ import annotations

import argparse
import math
import sys
import time

from x2robot import connect
from x2robot.sdk import (JointPositions, ManipulatorControlMode,
                         ManipulatorControlModeParam, RobotModeParam,
                         RobotWorkMode)

from .poses import JOINT_LIMITS, POSES, check_limits

LOWER = JOINT_LIMITS["lower"]
UPPER = JOINT_LIMITS["upper"]


def read_joints(arm):
    """读 6 个关节角（弧度）。"""
    return [float(x) for x in arm.get_joint_states().position[:6]]


def smoothstep(t):
    """t in [0,1] -> 0..1，两端导数为 0（缓入缓出）。"""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return 0.5 - 0.5 * math.cos(math.pi * t)


def plan_duration(delta, speed, min_duration=0.0):
    """按峰值速度规划总时长（秒）。"""
    return max(min_duration, (math.pi / 2.0) * delta / max(speed, 1e-3))


def move(arms, targets, speed=0.30, hz=50.0, tol=0.05, lag_abort=0.45,
         min_duration=0.0, hold_frames=6, stop=None):
    """平滑移动（调用前必须已切到 JOINT_POSITIONS）。

    arms    : {side: arm}
    targets : {side: [6]}；不在里面的臂保持当前位形（每帧一起下发，
              因为 set_manipulator_control_mode 是整机生效的）
    stop    : 可选回调，返回 True 时提前结束（例如桥接正在停机）

    返回 dict: ok / start / target / delta / duration / sent / max_lag /
              final / residual
    """
    sides = list(arms)
    start = {s: read_joints(arms[s]) for s in sides}
    tgt = {s: list(targets.get(s) or start[s]) for s in sides}
    delta = max(abs(tgt[s][i] - start[s][i]) for s in sides for i in range(6))
    duration = plan_duration(delta, speed, min_duration)
    res = {"ok": True, "start": start, "target": tgt, "delta": delta,
           "duration": duration, "sent": 0, "max_lag": 0.0,
           "final": dict(start), "residual": 0.0}
    if delta <= tol:
        res["residual"] = delta
        return res

    period = 1.0 / max(hz, 1.0)
    t0 = time.time()
    nxt = t0
    try:
        while True:
            if stop and stop():
                res["ok"] = False
                break
            el = time.time() - t0
            a = smoothstep(el / duration) if duration > 0 else 1.0
            cmd = {s: [start[s][i] + a * (tgt[s][i] - start[s][i])
                       for i in range(6)] for s in sides}

            # 实测落后检查（只在运动途中；结束后自然收敛）
            if a < 1.0:
                for s in sides:
                    now = read_joints(arms[s])
                    lag = max(abs(now[i] - cmd[s][i]) for i in range(6))
                    res["max_lag"] = max(res["max_lag"], lag)
                    if lag > lag_abort:
                        print("[!] %s 实测落后目标 %.3f rad (> %.2f), 中止"
                              % (s, lag, lag_abort), file=sys.stderr)
                        res["ok"] = False
                        break
                if not res["ok"]:
                    break

            for s in sides:
                arms[s].set_joint_positions(JointPositions(positions=cmd[s]))
            res["sent"] += 1

            if a >= 1.0:
                break
            nxt += period
            slip = nxt - time.time()
            if slip > 0:
                time.sleep(slip)
            else:
                nxt = time.time()

        # 末尾再发几次目标让它收敛
        for _ in range(hold_frames):
            for s in sides:
                arms[s].set_joint_positions(
                    JointPositions(positions=tgt[s]))
            time.sleep(0.03)
    finally:
        res["final"] = {s: read_joints(arms[s]) for s in sides}
        res["residual"] = max(abs(res["final"][s][i] - tgt[s][i])
                              for s in sides for i in range(6))
    return res


def goto_pose(host, pose, sides=("left", "right"), speed=0.30, hz=50.0,
              dry_run=False, max_step=None, tol=0.05, lag_abort=0.45,
              min_duration=0.0):
    """连接机器人，平滑移动到命名位形（pose 可以是名字或 6 个数）。

    返回进程退出码：0 成功 / 1 未完成 / 2 参数或限位错误。
    """
    if isinstance(pose, str):
        if pose not in POSES:
            print("未知位形 %r；可选: %s" % (pose, ", ".join(POSES)),
                  file=sys.stderr)
            return 2
        target, label = list(POSES[pose]), pose
    else:
        target, label = list(pose), "custom"

    if len(target) != 6:
        print("位形必须是 6 个数", file=sys.stderr)
        return 2
    viol = check_limits(target)
    if viol:
        for i, v, lo, hi in viol:
            print("[!] j%d 目标 %.3f 超出限位 [%.3f, %.3f]"
                  % (i + 1, v, lo, hi), file=sys.stderr)
        return 2

    r = connect(host)
    print("work_mode SDK:", r.system.set_work_mode(
        RobotModeParam(mode=RobotWorkMode.SDK)).is_success)

    arms = {"left": r.left_arm, "right": r.right_arm}
    moving = [s for s in sides if s in arms]
    if not moving:
        print("--side 无效", file=sys.stderr)
        return 2
    start = {s: read_joints(arms[s]) for s in arms}
    delta = max(abs(target[i] - start[s][i]) for s in moving for i in range(6))
    duration = plan_duration(delta, speed, min_duration)

    print("  位形 %s: %s" % (label, [round(x, 3) for x in target]))
    for s in moving:
        print("  %-5s 当前: %s" % (s, [round(x, 3) for x in start[s]]))
    print("  最大关节位移 %.3f rad  ->  规划 %.2f s（峰值 %.2f rad/s, %.0f Hz）"
          % (delta, duration, speed, hz))

    if delta <= tol:
        print("  已在容差内，无需移动")
        return 0
    if max_step and delta > max_step:
        print("[!] 位移 %.3f 超过 --max-step %.3f，拒绝执行"
              % (delta, max_step), file=sys.stderr)
        return 1
    if dry_run:
        print("  (dry-run，不执行)")
        return 0

    print("  切到 JOINT_POSITIONS ...")
    if not r.robot_control.set_manipulator_control_mode(
            ManipulatorControlModeParam(
                mode=ManipulatorControlMode.MANIPULATOR_JOINT_POSITIONS)
    ).is_success:
        print("[!] 模式切换失败，中止", file=sys.stderr)
        return 1
    try:
        res = move(arms, {s: target for s in moving}, speed=speed, hz=hz,
                   tol=tol, lag_abort=lag_abort, min_duration=min_duration)
    finally:
        try:
            r.robot_control.set_manipulator_control_mode(
                ManipulatorControlModeParam(
                    mode=ManipulatorControlMode.MANIPULATOR_END_POSE))
        except Exception as exc:
            print("切回 END_POSE 失败: %s" % exc, file=sys.stderr)

    for s in moving:
        print("  %-5s 最终: %s" % (s, [round(x, 3) for x in res["final"][s]]))
    print("  残差 %.3f rad   下发 %d 帧   最大跟随误差 %.3f rad"
          % (res["residual"], res["sent"], res["max_lag"]))
    good = res["ok"] and res["residual"] <= max(tol, 0.06)
    print("RESULT: %s" % ("OK" if good else "INCOMPLETE"))
    return 0 if good else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="关节空间平滑移动")
    ap.add_argument("--host", default="x2://127.0.0.1:50051")
    ap.add_argument("--side", choices=("left", "right", "both"), default="both")
    ap.add_argument("--pose", default="safe", help="命名位形: " + ", ".join(POSES))
    ap.add_argument("--target", default="", help="逗号分隔的 6 个关节角（覆盖 --pose）")
    ap.add_argument("--speed", type=float, default=0.30,
                    help="峰值关节速度 rad/s（0.3 约 17 度/秒）")
    ap.add_argument("--hz", type=float, default=50.0)
    ap.add_argument("--tol", type=float, default=0.05)
    ap.add_argument("--lag-abort", type=float, default=0.45)
    ap.add_argument("--max-step", type=float, default=0.0,
                    help="单关节位移上限 rad；0=不限制")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    sides = ("left", "right") if args.side == "both" else (args.side,)
    if args.target:
        try:
            pose = [float(x) for x in args.target.split(",")]
        except ValueError:
            print("--target 解析失败", file=sys.stderr)
            return 2
    else:
        pose = args.pose
    return goto_pose(args.host, pose, sides=sides, speed=args.speed,
                     hz=args.hz, dry_run=args.dry_run,
                     max_step=args.max_step or None, tol=args.tol,
                     lag_abort=args.lag_abort)


if __name__ == "__main__":
    sys.exit(main())
