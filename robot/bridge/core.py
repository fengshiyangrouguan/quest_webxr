"""Bridge 核心: 状态 + 生命周期 + 位置模式接口。

各 mixin 提供循环/子系统方法, 这里只做装配与对外接口。
"""
from __future__ import annotations

import math
import threading
import time

from x2robot.sdk import (ManipulatorControlMode, ManipulatorControlModeParam,
                         RobotModeParam, RobotWorkMode)

from . import config
from .config import SIDES
from .math3d import _dist, _new_pose, _sides_of
from .peripherals import AuxMixin
from .camera import CameraMixin
from .reader import ReaderMixin
from .reset import ResetMixin
from .servo import ServoMixin
from .status import StatusMixin


class Bridge(StatusMixin, ServoMixin, ReaderMixin, AuxMixin, CameraMixin, ResetMixin):


    def __init__(self, robot, no_home=False):
        self.r = robot
        self.no_home = no_home
        self.arms = {"left": robot.left_arm, "right": robot.right_arm}

        self.lock = threading.Lock()
        # 位置模式: 抓取基准 + 手部增量 (相对基准)
        self.grab = {s: None for s in SIDES}      # (x,y,z, qx,qy,qz,qw) 或 None
        self.dp = {s: [0.0, 0.0, 0.0] for s in SIDES}
        self.dq = {s: [0.0, 0.0, 0.0, 1.0] for s in SIDES}
        self.aim_prev = {s: None for s in SIDES}  # 目标跳变检测
        self.jumps = {s: 0 for s in SIDES}

        # ---- 外围子系统状态 ----
        self.aux_lock = threading.Lock()
        self.grip = {"left": 0.0, "right": 0.0}
        self.grip_dirty = True
        # 夹爪限速: grip 是目标, grip_cmd 是实际下发的中间值; grip_on 表示该侧
        # 是否收到过指令 (没有指令就绝不碰它, 避免启动时把夹爪拉走)。
        self.grip_cmd = {"left": None, "right": None}
        self.grip_on = {"left": False, "right": False}
        self.head = [0.0, 0.0]          # pitch, yaw (弧度)
        self.head_dirty = True
        self.head_until = 0.0
        self.lift = None                # m, None=未命令
        self.lift_dirty = False
        self.chassis = [0.0, 0.0, 0.0]       # vel_x, vel_y, vel_yaw
        self.chassis_t = 0.0
        self.chassis_mode_set = False
        self.resetting = False
        self.move_tag = ""              # 最近一次位形动作: "reset" / "to_safe"
        self.pose_moves = 0             # 位形动作完成计数 (页面据此判断回位结束)
        self.arm_lock = False           # 末端姿态锁 (锁定腕部, 控制台切换)
        self.wrist_offset = {s: 0.0 for s in SIDES}  # 腕部精准模式偏移 (rad)
        self.aux_actual = {}
        self.last_input = 0.0
        self.running = True
        self.abort_reason = ""
        self.start_t = time.time()

        # 实测: side -> (xyz, quat, t_perf)
        self.meas = {}
        self.act_speed = {s: 0.0 for s in SIDES}
        self.joints = {}
        self.meas_lock = threading.Lock()

        self.sent = 0
        self.servo_rate = 0.0
        self.read_rate = 0.0
        self.aux_rate = 0.0
        self.chassis_rate = 0.0
        self.grip_rate = 0.0
        self.write_fail = 0
        self.max_dev = 0.0
        self.maxdev = {"left": config.MAXDEV, "right": config.MAXDEV_R}
        self.harddev = config.HARDDEV
        self.hit_wall = {s: 0 for s in SIDES}
        self.stale = True
        self.fail = {s: 0 for s in SIDES}      # set_end_pose 返回失败次数
        self.ok = {s: 0 for s in SIDES}        # 成功次数

        self._pose = {"left": _new_pose(), "right": _new_pose()}
        self.home = {}
        self.origin = {}          # 启动位置, 永不改变 (绝对包络基准)
        # 积分出来的绝对目标 [x,y,z, qx,qy,qz,qw]
        self.aim = {s: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0] for s in SIDES}

    # ---------- 工具 ----------
    def _read(self, side):
        ep = self.arms[side].get_end_pose()
        p, q = ep.pose.position, ep.pose.orientation
        return ((p.x, p.y, p.z), (q.x, q.y, q.z, q.w), time.perf_counter())

    def _store(self, side, val):
        with self.meas_lock:
            prev = self.meas.get(side)
            self.meas[side] = val
            if prev is not None:
                dt = val[2] - prev[2]
                if dt > 1e-4:
                    v = _dist(val[0], prev[0]) / dt
                    self.act_speed[side] += 0.3 * (v - self.act_speed[side])

    def _snapshot(self):
        with self.meas_lock:
            return dict(self.meas)

    def _fill(self, side, xyz, q):
        pose = self._pose[side]
        pose.position.x, pose.position.y, pose.position.z = xyz
        pose.orientation.x, pose.orientation.y = q[0], q[1]
        pose.orientation.z, pose.orientation.w = q[2], q[3]
        return pose

    def _drive(self, target_l, target_r, sec):
        """低速保持/回位: 持续下发固定目标。两只臂都必须给目标。"""
        pl = self._fill("left", target_l[0], target_l[1])
        pr = self._fill("right", target_r[0], target_r[1])
        period = 1.0 / config.SERVO_HZ
        t0 = time.time()
        n = 0
        while time.time() - t0 < sec:
            self.arms["left"].set_end_pose(pl)
            self.arms["right"].set_end_pose(pr)
            n += 1
            time.sleep(period)
        return n

    # ---------- 初始化 ----------
    def prepare(self):
        r = self.r
        print("  work_mode  SDK :", r.system.set_work_mode(
            RobotModeParam(mode=RobotWorkMode.SDK)).is_success)
        print("  manip_mode END :", r.robot_control.set_manipulator_control_mode(
            ManipulatorControlModeParam(
                mode=ManipulatorControlMode.MANIPULATOR_END_POSE)).is_success)
        for side in SIDES:
            val = self._read(side)
            self.meas[side] = val
            print("  %-5s pos=(%.4f, %.4f, %.4f)" % ((side,) + val[0]))
            print("  %-5s joints=%s" % (side, [round(x, 3) for x in
                                              self.arms[side].get_joint_states().position[:6]]))

        print("  预热保持 %.1fs @%dHz ..." % (config.PRIME_SEC, config.SERVO_HZ))
        self._drive((self.meas["left"][0], self.meas["left"][1]),
                    (self.meas["right"][0], self.meas["right"][1]), config.PRIME_SEC)
        for side in SIDES:
            self.meas[side] = self._read(side)
        self.home = {s: (self.meas[s][0], self.meas[s][1]) for s in SIDES}
        self.origin = {s: (self.meas[s][0], self.meas[s][1]) for s in SIDES}
        for side in SIDES:
            p, q = self.home[side]
            self.aim[side] = [p[0], p[1], p[2], q[0], q[1], q[2], q[3]]
        print("  基准: L=(%.4f, %.4f, %.4f)  R=(%.4f, %.4f, %.4f)"
              % (self.home["left"][0] + self.home["right"][0]))

    # ---------- 控制接口 ----------
    def abort(self, reason):
        if self.abort_reason:
            return
        self.abort_reason = reason
        print("\n  [ABORT] %s" % reason)

    def soft_stop(self):
        """急停（软）：两只臂立刻转为保持当前位置，进程不退出，可继续接管。"""
        with self.lock:
            for s in SIDES:
                self.grab[s] = None
                self.dp[s] = [0.0, 0.0, 0.0]
                self.dq[s] = [0.0, 0.0, 0.0, 1.0]
            self.wrist_offset = {s: 0.0 for s in SIDES}
            self.last_input = 0.0
        with self.aux_lock:
            self.chassis = [0.0, 0.0, 0.0]
            self.chassis_t = 0.0
        print("\n  [STOP] 急停: 保持当前位置", flush=True)

    # ---------- 位置模式接口 ----------
    def begin_grab(self, side):
        """开始抓取: 以【当前末端位姿】为基准。"""
        with self.meas_lock:
            m = self.meas.get(side)
        if not m:
            return False
        p, q = m[0], m[1]
        with self.lock:
            self.grab[side] = (p[0], p[1], p[2], q[0], q[1], q[2], q[3])
            self.dp[side] = [0.0, 0.0, 0.0]
            self.dq[side] = [0.0, 0.0, 0.0, 1.0]
            self.last_input = time.perf_counter()
        print("  [grab] %s 基准 = (%.4f, %.4f, %.4f)" % ((side,) + p), flush=True)
        if self.arm_lock:
            print("  [grab] 末端姿态锁: 姿态目标固定为 LOCK_QUAT", flush=True)
        return True

    def end_grab(self, side):
        """松开: 保持当前目标不动 (不是回到基准!)。"""
        with self.lock:
            self.grab[side] = None
            self.last_input = time.perf_counter()
        print("  [release] %s 保持当前位置" % side, flush=True)

    def set_arm_lock(self, on):
        """控制台切换末端姿态锁; 只允许未抓取时改 (安全网)。"""
        on = bool(on)
        with self.lock:
            if any(self.grab[s] is not None for s in SIDES):
                print("  [lock] 忽略: 有抓取中", flush=True)
                return False
            changed = (on != self.arm_lock)
            self.arm_lock = on
            if changed or not on:
                # 锁状态变化/退出锁定时清掉精准微调，避免下次抓取时姿态跳变。
                self.wrist_offset = {s: 0.0 for s in SIDES}
        print("  [lock] 末端姿态锁 %s (to_safe -> %s)"
              % ("开" if self.arm_lock else "关",
                 "safe_lock" if self.arm_lock else "safe"), flush=True)
        return True

    def reset_wrist(self):
        """把腕部精准偏移归零（回位/回安全位/急停时用）。"""
        with self.lock:
            self.wrist_offset = {s: 0.0 for s in SIDES}

    def add_wrist_delta(self, side, delta):
        """腕部精准模式：在当前锁定姿态上叠加一小步工具 z 轴转动。

        只在末端姿态锁开启、且该侧已经 grab（离合按住）时生效，
        避免没握持时在后台累积目标，重新抓取时发生跳变。
        """
        if side not in SIDES:
            return False
        try:
            delta = float(delta)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(delta):
            return False
        with self.lock:
            if (not self.arm_lock or self.grab[side] is None
                    or self.resetting):
                return False
            value = self.wrist_offset[side] + delta
            self.wrist_offset[side] = max(-config.WRIST_LIMIT,
                                           min(config.WRIST_LIMIT, value))
        return True

    def set_delta(self, side, dp, dq):
        with self.lock:
            if len(dp) >= 3:
                self.dp[side] = [float(dp[0]), float(dp[1]), float(dp[2])]
            if len(dq) >= 4:
                n = math.sqrt(sum(float(c) * float(c) for c in dq[:4])) or 1.0
                self.dq[side] = [float(c) / n for c in dq[:4]]
            self.last_input = time.perf_counter()

    def run(self):
        self.prepare()
        threading.Thread(target=self.reader_loop, daemon=True).start()
        threading.Thread(target=self.aux_loop, daemon=True).start()
        threading.Thread(target=self.head_loop, daemon=True).start()
        threading.Thread(target=self.chassis_loop, daemon=True).start()
        threading.Thread(target=self.grip_loop, daemon=True).start()
        threading.Thread(target=self.servo_loop, daemon=True).start()

    def shutdown(self, home=True):
        time.sleep(0.3)
        self.running = False
        time.sleep(0.2)
        if home and not self.abort_reason:
            print("\n  回位中 (1.5s) ...")
            with self.meas_lock:
                m = dict(self.meas)
            self._drive((m["left"][0], m["left"][1]),
                        (m["right"][0], m["right"][1]), 0.2)
            self._drive(self.home["left"], self.home["right"], 1.5)
        elif self.abort_reason:
            print("\n  中止 -> 原地保持 1.5s")
            with self.meas_lock:
                m = dict(self.meas)
            self._drive((m["left"][0], m["left"][1]),
                        (m["right"][0], m["right"][1]), 1.5)
        time.sleep(0.3)

        # 回位后重新读数 (读数线程已停, 必须重新读)
        try:
            final = {s: self._read(s) for s in SIDES}
        except Exception:
            final = self._snapshot()
        print("  最终位置: L=(%.4f, %.4f, %.4f)  R=(%.4f, %.4f, %.4f)"
              % (final["left"][0] + final["right"][0]))
        print("  回位残差: L=%.1fmm  R=%.1fmm"
              % (_dist(final["left"][0], self.home["left"][0]) * 1000,
                 _dist(final["right"][0], self.home["right"][0]) * 1000))
        for side in SIDES:
            try:
                js = [round(x, 3) for x in
                      self.arms[side].get_joint_states().position[:6]]
            except Exception:
                js = []
            print("  最终关节 %-5s: %s" % (side, js))
