"""TCP 输入源: JSON 行协议 + 状态/画面广播。"""
from __future__ import annotations

import json
import socket
import threading
import time

from . import config
from .config import SIDES
from .math3d import _sides_of
from .core import Bridge


def tcp_source(bridge: Bridge, port, cam_on=True):
    """TCP 服务: 收 JSON 指令行; 同时把状态回传给所有已连接客户端。

    支持多客户端 (页面 + 调试脚本可同时连)。
    状态行: {"type":"status", "servo_hz":..., ...}
    """
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", port))
    server.listen(4)
    server.settimeout(0.5)
    clients = set()
    clock = threading.Lock()
    print(f"\n[TCP] 监听 :{port}  (JSON 行: grab/delta/gripper/head/lift/chassis/reset/to_safe/stop/cam_cfg)")

    def broadcast(payload):
        with clock:
            peers = list(clients)
        dead = []
        for c in peers:
            try:
                c.sendall(payload)
            except OSError:
                dead.append(c)
        if dead:
            with clock:
                for c in dead:
                    clients.discard(c)
                    try:
                        c.close()
                    except OSError:
                        pass

    def status_loop():
        while bridge.running and not bridge.abort_reason:
            time.sleep(0.25)
            try:
                msg = dict(bridge.status_dict(), type="status")
                broadcast((json.dumps(msg) + "\n").encode())
            except Exception:
                continue

    threading.Thread(target=status_loop, daemon=True).start()

    # 相机: H.264/fMP4 分片以 {"type":"h264","cam":"<名>","data":"<base64>"} 广播
    # mp4mux 只在启动时发一次 init 段 (ftyp/moov), 晚连的页面会缺 moov ->
    # MSE 建不出 SourceBuffer。这里缓存 init, 新客户端连上时补发。
    init_lines = {}
    init_buf = {}
    if cam_on:
        import base64 as _b64

        def on_cam(cam, chunk):
            try:
                if cam not in init_lines:
                    # init 段跨多个 chunk (ftyp 一片, moov 一片), 凑齐 avcC 再发
                    init_buf[cam] = init_buf.get(cam, b"") + chunk
                    if b"avcC" not in init_buf[cam]:
                        return
                    data = init_buf.pop(cam)
                    line = (json.dumps({"type": "h264", "cam": cam,
                                        "data": _b64.b64encode(data).decode()})
                            + "\n").encode()
                    init_lines[cam] = line
                    broadcast(line)
                    return
                b64 = _b64.b64encode(chunk).decode()
                broadcast((json.dumps({"type": "h264", "cam": cam, "data": b64})
                           + "\n").encode())
            except Exception:
                pass

        threading.Thread(target=bridge.cam_loop, args=(on_cam,), daemon=True).start()

    def client_loop(conn, addr):
        buf = b""
        conn.settimeout(0.5)
        # 新客户端先补发 init 段, 否则 MSE 没有 moov
        for line in list(init_lines.values()):
            try:
                conn.sendall(line)
            except OSError:
                break
        try:
            while bridge.running and not bridge.abort_reason:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:
                        continue
                    mtype = msg.get("type")

                    if mtype == "gripper":
                        for s in SIDES:
                            if s in msg:
                                bridge.set_gripper(s, msg[s])
                        continue
                    if mtype == "head":
                        bridge.set_head(msg.get("pitch", 0.0), msg.get("yaw", 0.0))
                        continue
                    if mtype == "lift":
                        bridge.set_lift(msg.get("pos", 0.0))
                        continue
                    if mtype == "chassis":
                        bridge.set_chassis(msg.get("vx", 0.0), msg.get("vy", 0.0),
                                           msg.get("vyaw", 0.0))
                        continue
                    if mtype == "reset":
                        bridge.request_reset()        # reset = 回 zero
                        continue
                    if mtype == "to_safe":
                        bridge.request_to_safe()      # to_safe = 回 safe
                        continue
                    if mtype == "arm_lock":
                        # 控制台切换末端姿态锁; 只允许未抓取时改
                        bridge.set_arm_lock(bool(msg.get("on", False)))
                        continue
                    if mtype == "wrist":
                        # 精准控制模式：增量 (rad)，桥接按工具 z 轴叠加到锁定姿态
                        for s in SIDES:
                            if s in msg:
                                bridge.add_wrist_delta(s, msg[s])
                        continue
                    if mtype == "stop":
                        bridge.soft_stop()            # 急停(软): 保持当前位置
                        continue
                    if mtype == "cam_cfg":
                        if "fps" in msg:
                            config.CAM_FPS = max(1, min(30, int(msg["fps"])))
                        if "w" in msg:
                            config.CAM_W = max(160, min(3840, int(msg["w"])))
                        if "w_arm" in msg:
                            config.CAM_W_ARM = max(160, min(1920, int(msg["w_arm"])))
                        if "bitrate" in msg:
                            config.CAM_BITRATE = max(100, int(msg["bitrate"]))
                        if "bitrate_arm" in msg:
                            config.CAM_BITRATE_ARM = max(100, int(msg["bitrate_arm"]))
                        if "gop" in msg:
                            config.CAM_GOP = max(1, int(msg["gop"]))
                        continue

                    if mtype in ("grab", "release"):
                        sides = _sides_of(msg)
                        for s in sides:
                            if mtype == "grab":
                                bridge.begin_grab(s)
                            else:
                                bridge.end_grab(s)
                        continue

                    if mtype == "delta":
                        for s in SIDES:
                            d = msg.get(s)
                            if not isinstance(d, dict):
                                continue
                            bridge.set_delta(s, d.get("dp") or (),
                                              d.get("dq") or ())
                        continue

                    if mtype:
                        continue      # 其他类型 (diag 等) 忽略
        except Exception as exc:
            print("  [TCP] %s 断开: %s" % (addr[0], exc))
        finally:
            with clock:
                clients.discard(conn)
            try:
                conn.close()
            except OSError:
                pass
            print("  [TCP] %s 断开" % addr[0], flush=True)

    while bridge.running and not bridge.abort_reason:
        try:
            conn, addr = server.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        with clock:
            clients.add(conn)
        print("  [TCP] 连接 %s:%d" % addr[:2])
        threading.Thread(target=client_loop, args=(conn, addr), daemon=True).start()
    server.close()
