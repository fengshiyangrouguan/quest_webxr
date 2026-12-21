"""外围子系统: 夹爪 / 头部 / 升降台 / 底盘。

(模块名不用 aux.py —— AUX 是 Windows 保留设备名, 文件会写不进去。)
"""
from __future__ import annotations

import time

from x2robot.sdk import (ChassisControlMode, ChassisControlModeParam,
                         ChassisVelocity, GripperPosition, HeadPose,
                         LiftPosition)

from . import config
from .config import (CHASSIS_HZ, CHASSIS_TIMEOUT, CHASSIS_VMAX, CHASSIS_WMAX,
                     GRIP_HZ, GRIPPER_MAX, HEAD_HZ, LIFT_MAX, SIDES)


class AuxMixin:


    def aux_loop(self):
        """升降 / 回读; 头部在 head_loop, 底盘在 chassis_loop, 夹爪在 grip_loop。"""
        period = 0.05
        n_aux = 0
        t0 = time.time()
        n_rate = 0
        while self.running:
            try:
                with self.aux_lock:
                    lp = self.lift
                    ld, self.lift_dirty = self.lift_dirty, False

                if ld and lp is not None and not self.resetting:
                    self.r.lift.set_lift_position(LiftPosition(position=lp))

                # 每 0.5s 读一次实际值 —— 状态里必须报机器人真实状态, 不是我的指令
                n_aux += 1
                if n_aux % 10 == 0 and not self.resetting:
                    act = {}
                    try:
                        act["grip"] = {
                            "left": round(self.r.left_gripper.get_position().position, 3),
                            "right": round(self.r.right_gripper.get_position().position, 3),
                        }
                    except Exception:
                        pass
                    try:
                        hp = self.r.head.get_pose()
                        act["head"] = [round(hp.pitch, 1), round(hp.yaw, 1)]
                    except Exception:
                        pass
                    try:
                        act["lift"] = round(self.r.lift.get_lift_position().position, 3)
                    except Exception:
                        pass
                    with self.aux_lock:
                        self.aux_actual = act
            except Exception as exc:
                print("  [aux] %s: %s" % (type(exc).__name__, exc), flush=True)
                time.sleep(0.5)
            n_rate += 1
            el = time.time() - t0
            self.aux_rate = n_rate / el if el > 0 else 0.0
            time.sleep(period)

    def grip_loop(self):
        """夹爪单独 30Hz: 限速斜坡不再和升降/回读抢 aux_loop。

        实测 aux_loop 被 0.5s 一次的 3~4 个回读 RPC 拖到 ~12Hz,
        夹爪限速跟着只有 12Hz 台阶 -> 手感一顿一顿。这里独立定频。
        """
        period = 1.0 / GRIP_HZ
        t0 = time.time()
        n = 0
        while self.running:
            with self.aux_lock:
                gt = dict(self.grip)
                gc = dict(self.grip_cmd)
                gon = dict(self.grip_on)
                resetting = self.resetting
            if not resetting:
                step = config.GRIP_RATE * period
                if step <= 0:
                    step = 1e9             # 0 = 关闭限速 (直接到位)
                for s in SIDES:
                    if not gon[s]:
                        continue
                    cur = gc[s]
                    if cur is None:
                        try:
                            cur = float(getattr(self.r, s + "_gripper")
                                        .get_position().position)
                        except Exception:
                            cur = gt[s]
                    d = gt[s] - cur
                    if abs(d) > 1e-4:
                        cur += max(-step, min(step, d))
                        gc[s] = cur
                        try:
                            getattr(self.r, s + "_gripper").set_position(
                                GripperPosition(position=cur))
                        except Exception as exc:
                            self.grip_err = getattr(self, "grip_err", 0) + 1
                            if self.grip_err in (1, 100, 1000):
                                print("  [grip] %s: %s"
                                      % (type(exc).__name__, exc), flush=True)
                    else:
                        gc[s] = gt[s]
                with self.aux_lock:
                    self.grip_cmd = gc
            n += 1
            el = time.time() - t0
            self.grip_rate = n / el if el > 0 else 0.0
            time.sleep(period)

    def head_loop(self):
        """头部单独一条线程, 50Hz。

        原先 head 和夹爪/升降/底盘/回读一起挤在 20Hz 的 aux_loop 里:
        转头时目标最多要等 50ms 才被消费一次, 而且每一帧都得排在
        gripper/set_velocity/回读 RPC 后面 -> 头显里就是一顿一顿的。
        这里只做一件事: 有新目标(或变化后 0.6s 内)就下发 set_pose。
        """
        period = 1.0 / HEAD_HZ
        while self.running:
            with self.aux_lock:
                h = list(self.head)
                dirty, self.head_dirty = self.head_dirty, False
                until = self.head_until
            # 头部和双臂是两套独立执行器: 关节空间回位 (to_safe/reset) 期间
            # 也照常下发头部目标。否则接管/回位那几秒里转头完全没反应,
            # 看起来像"头部不受控、运动结束才重置基准"。
            if dirty or time.perf_counter() < until:
                try:
                    self.r.head.set_pose(HeadPose(pitch=h[0], yaw=h[1]))
                except Exception as exc:
                    print("  [head] %s: %s" % (type(exc).__name__, exc), flush=True)
            time.sleep(period)

    def chassis_loop(self):
        """底盘单独 30Hz 定频重发速度指令。

        原先底盘和夹爪/升降/回读共用 20Hz aux_loop: 夹爪限速一开始下发,
        或 0.5s 回读的 3~4 个 RPC 一慢, set_velocity 的间隔就抖一下,
        速度控制器收到的更新不均匀 -> 底座一冲一冲。
        """
        period = 1.0 / CHASSIS_HZ
        t0 = time.time()
        n = 0
        active = False
        while self.running:
            with self.aux_lock:
                ch = list(self.chassis)
                t = self.chassis_t
                resetting = self.resetting
            live = (time.perf_counter() - t) < CHASSIS_TIMEOUT
            vx, vy, vyaw = (ch if live else (0.0, 0.0, 0.0))
            if not resetting and (live or active):
                try:
                    if live and not self.chassis_mode_set:
                        self.r.chassis.set_control_mode(
                            ChassisControlModeParam(mode=ChassisControlMode.VELOCITY))
                        self.chassis_mode_set = True
                    self.r.chassis.set_velocity(ChassisVelocity(
                        vel_x=vx, vel_y=vy, vel_yaw=vyaw))
                    active = live
                except Exception as exc:
                    self.chassis_err = getattr(self, "chassis_err", 0) + 1
                    if self.chassis_err in (1, 100, 1000):
                        print("  [chassis] %s: %s" % (type(exc).__name__, exc),
                              flush=True)
            n += 1
            el = time.time() - t0
            self.chassis_rate = n / el if el > 0 else 0.0
            time.sleep(period)

    # ---------- 外围子系统接口 ----------
    def set_gripper(self, side, val):
        with self.aux_lock:
            self.grip[side] = max(0.0, min(GRIPPER_MAX, float(val)))
            self.grip_on[side] = True
            self.grip_dirty = True

    def set_head(self, pitch, yaw):
        """HeadPose 单位是【弧度】(文档写 degrees 是错的, 传角度回
        "Head pose is not valid")。

        限位取 config.HEAD_*: X1 标称 yaw ±1.20, 但左右顶到极限时电机
        会顶住硬限位发出异响, 所以内侧收 0.08 rad (≈4.6°, 见 config.py)。

        头部和末端一样是伺服目标, 单发偶尔不生效, 变化后连发 0.6s 更稳
        (由 head_loop 以 50Hz 重复, 不再占用 20Hz 的 aux_loop)。
        """
        with self.aux_lock:
            self.head = [max(config.HEAD_PITCH_MIN,
                             min(config.HEAD_PITCH_MAX, float(pitch))),
                         max(-config.HEAD_YAW_MAX,
                             min(config.HEAD_YAW_MAX, float(yaw)))]
            self.head_dirty = True
            self.head_until = time.perf_counter() + 0.6

    def set_lift(self, pos):
        with self.aux_lock:
            self.lift = max(0.0, min(LIFT_MAX, float(pos)))
            self.lift_dirty = True

    def set_chassis(self, vx, vy=0.0, vyaw=0.0):
        vx = max(-CHASSIS_VMAX, min(CHASSIS_VMAX, float(vx)))
        vy = max(-CHASSIS_VMAX, min(CHASSIS_VMAX, float(vy)))
        vyaw = max(-CHASSIS_WMAX, min(CHASSIS_WMAX, float(vyaw)))
        with self.aux_lock:
            self.chassis = [vx, vy, vyaw]
            self.chassis_t = time.perf_counter()
