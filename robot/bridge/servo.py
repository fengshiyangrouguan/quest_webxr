"""500Hz 伺服循环 (位置模式)。"""
from __future__ import annotations

import math
import time

from .config import SERVO_HZ, WATCHDOG, SIDES
from .math3d import _dist, q_from_rotvec, q_mul, q_norm
from ..poses import LOCK_QUAT

# 末端姿态锁的目标 (工具世界朝向, 对应 safe_lock 位形; 已归一化)
LOCK_Q = tuple(LOCK_QUAT)


class ServoMixin:


    # ---------- 伺服线程 ----------
    def servo_loop(self):
        period = 1.0 / SERVO_HZ
        t0 = time.time()
        t_prev = time.perf_counter()
        n = 0
        nxt = t0
        while self.running:
            now = time.perf_counter()
            dt = min(max(now - t_prev, 0.0005), 0.02)
            t_prev = now
            with self.lock:
                stale = (now - self.last_input) > WATCHDOG
            self.stale = stale
            with self.meas_lock:
                meas = dict(self.meas)

            ok = True
            for side in SIDES:
                p, q, _t = meas[side]
                aim = self.aim[side]
                with self.lock:
                    grab = self.grab[side]
                    dp = tuple(self.dp[side])
                    dq = tuple(self.dq[side])
                    wrist = self.wrist_offset[side]

                if grab is not None:
                    # ---------- 位置模式: 绝对目标, 不做任何积分 ----------
                    # 末端目标 = 抓取时的末端位姿 + 手部位移(已换到机器人轴)
                    # 速度/加减速完全交给控制器自己规划 —— 这是它原生的工作方式。
                    tx = grab[0] + dp[0]
                    ty = grab[1] + dp[1]
                    tz = grab[2] + dp[2]
                    qn = q_norm(q_mul(grab[3:7], dq))
                    if self.arm_lock:
                        # 末端姿态锁: 锁定安全位工具朝向；精准模式再绕工具 z 轴叠加偏移
                        qn = q_norm(q_mul(
                            LOCK_Q, q_from_rotvec((0.0, 0.0, wrist))))

                    hx, hy, hz = self.home[side][0]
                    dx, dy, dz = tx - hx, ty - hy, tz - hz
                    dist = math.sqrt(dx * dx + dy * dy + dz * dz)
                    lim = self.maxdev[side]
                    if lim > 0 and dist > lim:
                        k = lim / dist
                        tx = hx + dx * k
                        ty = hy + dy * k
                        tz = hz + dz * k

                    aim[0], aim[1], aim[2] = tx, ty, tz
                    aim[3], aim[4], aim[5], aim[6] = qn
                else:
                    # ---------- 未抓取: 保持当前位置 ----------
                    # 直接跟随实测, 不发任何"往前推"的目标
                    aim[0], aim[1], aim[2] = p
                    aim[3], aim[4], aim[5], aim[6] = q
                    qn = q

                # ---- 目标瞬移检测: 位置模式本质风险是"手部跳变原样变成末端瞬移"。
                # 单周期 (2ms) 目标跳变超过 5mm 就记录, 用来定位跳变来源。
                pa = self.aim_prev.get(side)
                if pa is not None:
                    ja = math.sqrt(sum((aim[i] - pa[i]) ** 2 for i in range(3)))
                    if ja > 0.005:
                        with self.lock:
                            gv = self.grab[side] is not None
                            dpv = [round(c * 1000, 1) for c in self.dp[side]]
                        print("  [!] %s 目标瞬移 %6.1fmm  (%7.1f,%7.1f,%7.1f) -> "
                              "(%7.1f,%7.1f,%7.1f)  grab=%s dp=%s"
                              % (side, ja * 1000, pa[0] * 1000, pa[1] * 1000,
                                 pa[2] * 1000, aim[0] * 1000, aim[1] * 1000,
                                 aim[2] * 1000, gv, dpv), flush=True)
                        self.jumps[side] += 1
                self.aim_prev[side] = (aim[0], aim[1], aim[2])

                if self.resetting:
                    continue          # 复位期间由 _do_reset 独占控制

                try:
                    res = self.arms[side].set_end_pose(
                        self._fill(side, (aim[0], aim[1], aim[2]), qn))
                    if res is not None and getattr(res, "is_success", True) is False:
                        self.fail[side] += 1
                        self.ok[side] = 0
                        if self.fail[side] in (1, 50, 500):
                            print("  [!] %s set_end_pose 返回失败 %s (累计 %d)"
                                  % (side, getattr(res, "error_message", ""),
                                     self.fail[side]))
                        if self.fail[side] > 2000:
                            self.abort("%s set_end_pose 持续返回失败" % side)
                    else:
                        self.ok[side] += 1
                        self.fail[side] = 0
                except Exception as exc:
                    self.write_fail += 1
                    ok = False
                    if self.write_fail in (1, 20):
                        print("  [!] set_end_pose 失败 (%d): %s"
                              % (self.write_fail, type(exc).__name__))
                    if self.write_fail > 20:
                        self.abort("连续写入失败: %s" % exc)
            if ok:
                self.write_fail = 0

            n += 1
            el = time.time() - t0
            self.servo_rate = n / el if el > 0 else 0.0
            self.sent = n

            if n % 25 == 0:
                for side in SIDES:
                    d = _dist(meas[side][0], self.home[side][0])
                    if d > self.max_dev:
                        self.max_dev = d
                    # 不中止 —— 目标已经被夹在 self.maxdev[side] 以内, 手臂物理上
                    # 到不了更远。再来一次硬中止只会把整场会话杀掉。
                    # 想要继续往同一方向走: 松手 (=v0) -> 自动重锚 -> 再握持。
                    if d >= self.maxdev[side] * 0.98:
                        self.hit_wall[side] += 1
                    elif self.hit_wall[side]:
                        self.hit_wall[side] = 0
                    if self.harddev > 0:
                        da = _dist(meas[side][0], self.origin[side][0])
                        if da > self.harddev:
                            self.abort("%s 臂距启动位置 %.0fmm 超过绝对包络 %.0fmm"
                                       % (side, da * 1000, self.harddev * 1000))

            nxt += period
            slip = nxt - time.time()
            if slip > 0:
                time.sleep(slip)
            else:
                nxt = time.time()
