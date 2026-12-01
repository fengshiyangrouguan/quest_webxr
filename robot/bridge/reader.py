"""100Hz 实测位姿读数。"""
from __future__ import annotations

import time

from .config import READ_HZ, SIDES


class ReaderMixin:


    # ---------- 读数线程 ----------
    def reader_loop(self):
        period = 1.0 / READ_HZ
        t0 = time.time()
        n = 0
        while self.running:
            for side in SIDES:
                try:
                    self._store(side, self._read(side))
                except Exception:
                    continue
            if n % 10 == 0:
                for side in SIDES:
                    try:
                        js = self.arms[side].get_joint_states()
                        with self.meas_lock:
                            self.joints[side] = tuple(js.position[:6])
                    except Exception:
                        pass
            n += 1
            el = time.time() - t0
            self.read_rate = n / el if el > 0 else 0.0
            time.sleep(period)
