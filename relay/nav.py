"""机器人导航/建图接口 (当前 X2Robot WebUI 的 rosbridge 服务)。

relay 在 PC 上直接连机器人 rosbridge :9090，不走桥接 :
  /local_nav/*  (建图/地图/导航点/导航)
  /application/request/start_build_map 等
  /recorder/trajectory_rewind_act (A/D 轨迹回放, 可选)
"""
from __future__ import annotations

import base64
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import rosapi_query as R  # noqa: E402


def _quat_yaw(q) -> float:
    if not isinstance(q, dict):
        return 0.0
    x = float(q.get("x", 0.0))
    y = float(q.get("y", 0.0))
    z = float(q.get("z", 0.0))
    w = float(q.get("w", 1.0))
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def _pose(x, y, yaw) -> dict:
    yaw = float(yaw or 0.0)
    return {
        "header": {
            "stamp": {"sec": int(time.time()), "nanosec": 0},
            "frame_id": "map",
        },
        "pose": {
            "position": {"x": float(x), "y": float(y), "z": 0.0},
            "orientation": {
                "x": 0.0, "y": 0.0,
                "z": math.sin(yaw / 2.0), "w": math.cos(yaw / 2.0),
            },
        },
    }


class NavClient:
    def __init__(self, host: str, port: int = 9090):
        self.host = host
        self.port = port

    def _call(self, service: str, args=None, wait: float = 8.0) -> dict:
        c = R.Client(self.host, self.port)
        try:
            r = c.call(service, args or {}, wait=wait)
        finally:
            try:
                c.sock.close()
            except Exception:
                pass
        if not isinstance(r, dict):
            return {"ok": False, "error": "bad response"}
        if "__error__" in r:
            return {"ok": False, "error": str(r["__error__"])}
        r = dict(r)
        r["ok"] = bool(r.get("success", r.get("res", False)))
        return r

    # ---------- 地图 / 建图 / 定位 ----------
    def maps(self) -> dict:
        return self._call("/local_nav/local_get_map_list", {}, 15.0)

    def map_info(self, name: str) -> dict:
        if not name:
            return {"ok": False, "error": "map_name is required"}
        r = self._call("/local_nav/get_map_info", {"map_name": name}, 40.0)
        if not r.get("ok"):
            return r
        md = r.get("map_data") or {}
        info = md.get("info") or {}
        data = md.get("data") or []
        raw = bytes((int(v) & 0xFF) for v in data)
        pos = ((info.get("origin") or {}).get("position") or {})
        q = ((info.get("origin") or {}).get("orientation") or {})
        return {
            "ok": True,
            "map": {
                "name": name,
                "width": int(info.get("width") or 0),
                "height": int(info.get("height") or 0),
                "resolution": float(info.get("resolution") or 0.0),
                "origin": {
                    "x": float(pos.get("x") or 0.0),
                    "y": float(pos.get("y") or 0.0),
                    "yaw": _quat_yaw(q),
                },
                "data_b64": base64.b64encode(raw).decode(),
            },
            "message": r.get("message", ""),
        }

    def points(self, name: str) -> dict:
        if not name:
            return {"ok": False, "error": "map_name is required"}
        r = self._call("/local_nav/get_patrol_point_by_map_name",
                       {"map_name": name}, 15.0)
        if not r.get("ok"):
            return r
        raw = r.get("patrol_points") or "[]"
        try:
            pts = json.loads(raw)
        except Exception:
            pts = []
        r["points"] = pts
        return r

    def start_mapping(self) -> dict:
        return self._call("/application/request/start_build_map", {}, 20.0)

    def stop_mapping(self) -> dict:
        return self._call("/application/request/stop_build_map", {}, 20.0)

    def save_map(self, name: str) -> dict:
        if not name:
            return {"ok": False, "error": "map_name is required"}
        return self._call("/local_nav/save_mapping", {"map_name": name}, 30.0)

    def cancel_mapping(self) -> dict:
        return self._call("/local_nav/cancel_mapping", {}, 15.0)

    def switch_localization(self, mode) -> dict:
        return self._call("/application/switch_localization",
                          {"mode": int(mode)}, 15.0)

    def start_global_local(self, map_name: str) -> dict:
        """在当前地图上启动定位 (SwitchLocalization 只切模式, 不会加载地图)。"""
        if not map_name:
            return {"ok": False, "error": "map_name is required"}
        return self._call("/local_nav/start_global_local", {
            "map_name": map_name,
            "use_init_pose": False,
            "init_pose": {
                "position": {"x": 0.0, "y": 0.0, "z": 0.0},
                "orientation": {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0},
            },
        }, 30.0)

    # ---------- 导航点 ----------
    def record_point(self, ptype, name: str) -> dict:
        if not name:
            return {"ok": False, "error": "point_name is required"}
        return self._call("/local_nav/record_point",
                          {"type": int(ptype), "point_name": name}, 15.0)

    def record_pose(self, map_name: str, name: str, x, y, yaw) -> dict:
        if not map_name or not name:
            return {"ok": False, "error": "map_name/pose_name required"}
        return self._call("/local_nav/record_pose_by_select",
                          {"map_name": map_name, "pose_name": name,
                           "select_pose": _pose(x, y, yaw)}, 15.0)

    def delete_point(self, map_name: str, name: str, ptype) -> dict:
        if not map_name or not name:
            return {"ok": False, "error": "map_name/point_name required"}
        return self._call("/local_nav/delete_map_point_with_map_name",
                          {"type": int(ptype), "point_name": name,
                           "map_name": map_name}, 15.0)

    # ---------- 导航 ----------
    def go(self, ptype, x, y, yaw) -> dict:
        return self._call("/local_nav/navigation_point",
                          {"type": int(ptype), "target_pose": _pose(x, y, yaw)},
                          15.0)

    def pause_nav(self) -> dict:
        return self._call("/local_nav/pause_navigation_task", {}, 15.0)

    def resume_nav(self) -> dict:
        return self._call("/local_nav/resume_navigation_task", {}, 15.0)

    def stop_nav(self) -> dict:
        return self._call("/local_nav/stop_navigation_task", {}, 15.0)
