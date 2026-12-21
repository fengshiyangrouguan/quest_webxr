"""位形动作：reset = 回 zero；to_safe = 回 safe。

语义约定（全项目统一）：
  * reset   永远指「回零位」    -> POSES["zero"]
  * to_safe 指「回安全位形」     -> POSES["safe"]

两者都只做关节空间平滑移动，不清故障、不做 homing。
插值复用 robot.joint_move。
"""
from __future__ import annotations

import threading
import time

from x2robot.sdk import ManipulatorControlMode, ManipulatorControlModeParam

from ..joint_move import move
from ..poses import POSES
from .config import SIDES


class ResetMixin:

    # ---------- 对外接口 ----------
    def request_reset(self):
        """reset = 回零位。只动机械臂, 头部与机械臂解耦, 这里不碰头部。"""
        return self._start_pose_move(POSES["zero"], "reset")

    def request_to_safe(self):
        """to_safe = 回安全位形。只动机械臂, 不碰头部。
        末端姿态锁开启时用 safe_lock (腕部锁定用的安全位)。"""
        target = (POSES["safe_lock"] if getattr(self, "arm_lock", False)
                  else POSES["safe"])
        return self._start_pose_move(target, "to_safe")

    def _start_pose_move(self, target, tag):
        if self.resetting:
            print("  [%s] 忽略: 位形动作进行中" % tag, flush=True)
            return False
        self.reset_wrist()
        self.resetting = True
        self.move_tag = tag
        threading.Thread(target=self._do_pose_move, args=(target, tag),
                         daemon=True).start()
        return True

    def _do_pose_move(self, target, tag):
        """双臂平滑移动到 target。

        【必须自己插值】: set_joint_positions 是"直接过去"的, 一次性下发大角度差
        会全速甩过去 (历史上就是这么出事的)。插值复用 robot.joint_move.move,
        峰值 0.6rad/s, 最短 0.3s (原来 0.3/0.6 太慢)。
        """
        print("\n  [%s] 开始, 目标 %s" % (tag, target), flush=True)
        try:
            time.sleep(0.15)                      # 让伺服线程停发
            r = self.r
            if not r.robot_control.set_manipulator_control_mode(
                    ManipulatorControlModeParam(
                        mode=ManipulatorControlMode.MANIPULATOR_JOINT_POSITIONS)
            ).is_success:
                print("  [%s] 模式切换失败" % tag, flush=True)
                return
            arms = {"left": r.left_arm, "right": r.right_arm}
            res = move(arms, {s: target for s in SIDES},
                       speed=0.60, hz=50.0, min_duration=0.3,
                       stop=lambda: not self.running)
            time.sleep(0.25)
            r.robot_control.set_manipulator_control_mode(
                ManipulatorControlModeParam(
                    mode=ManipulatorControlMode.MANIPULATOR_END_POSE))
            print("  [%s] 完成 (残差 %.3f rad)" % (tag, res["residual"]), flush=True)
        except Exception as exc:
            print("  [%s] 异常: %s: %s" % (tag, type(exc).__name__, exc), flush=True)
        finally:
            self.resetting = False
            # 完成计数: 页面用 status.aux.pose_moves 判断"回零/回安全位"是否结束,
            # 再决定何时重建头部基准 (不靠猜时间)。
            self.pose_moves += 1
