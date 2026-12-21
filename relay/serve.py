#!/usr/bin/env python3
"""WebXR -> 机器人 TCP 适配服务（aiohttp 版）。

架构:
    Quest 浏览器 --wss--> 本服务 (TLS + 静态页 + WebSocket)
                            │
                            └─ JSON 行 --> 机器人 :9200  (robot.bridge)
                            ^
                            └─ 状态/画面行 <-- 机器人        (HUD)

为什么这样设计:
  * 浏览器不能开裸 TCP, 只能走 WebSocket; 本机做 WS -> TCP 的转接。
  * 桥接在机器人本机跑 (gRPC localhost, 500Hz 才够快), 本服务只做转接。

行为:
  * WS 全断开时主动下发一帧零速度 (不等机器人 0.3s 看门狗)
  * 每个页面每秒收到一条 {"type":"relay","hz":...}, 汇报上行频率
  * 页面回传的 {"type":"diag"} 只打印到服务端日志, 不转发给机器人
  * 静态页在 web/, 构建号注入 xr.html 的 __BUILD__

用法:
    python relay/serve.py --tcp-target 192.168.40.10:9200 --cert-ip 192.168.40.8
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from aiohttp import WSMsgType, web
import aiohttp

from rosbag import OfficialBag
from nav import NavClient, _quat_yaw

HERE = Path(__file__).resolve().parent      # relay/
ROOT = HERE.parent                          # 仓库根
WEB = ROOT / "web"                          # 静态页目录
VOICE_DIR = ROOT / "voice_zh_final"         # 语音提醒 wav

ZERO_JSON = (json.dumps({"left": [0.0] * 6, "right": [0.0] * 6}) + "\n").encode()

# ---------------------------------------------------------------- 控制台配置 / 数采

SETTINGS_FILE = ROOT / "console_settings.json"
REC_DIR = ROOT / "recordings"

DEFAULT_SETTINGS = {
    "project": "demo",
    "path": "",                  # 空 = 副本不下载, 只留机器人 bags_local
    "width": 1280,
    "bitrate": 4000,
    "voice_on": True,            # XR 语音提醒开关
    "voice_volume": 0.8,         # 0.0 ~ 1.0
    "arm_lock": False,           # 末端关节锁死（锁住腕部姿态）
    "precision": False,          # 精准控制模式（左右摇杆微调腕部 j6）
    "grip_close": 0.0,           # 夹爪"闭合"目标位置 0 ~ 1.5 (0=完全闭合)
    "grip_threshold": 0.5,       # 扳机阈值 0.05 ~ 0.95 (超过=闭合, 低于阈值-6%=张开)
    "head_mode": "headset",      # headset | stick
}


def load_settings() -> dict:
    out = dict(DEFAULT_SETTINGS)
    stored = {}
    try:
        d = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            stored = d
            out.update({k: d[k] for k in DEFAULT_SETTINGS if k in d})
    except Exception:
        pass
    # 兼容旧设置文件：以前只有 arm_lock，没有 precision 字段。
    if "precision" not in stored and out.get("arm_lock"):
        out["precision"] = True
    if not out.get("arm_lock"):
        out["precision"] = False
    return out


def save_settings(d: dict) -> dict:
    s = load_settings()
    for k in DEFAULT_SETTINGS:
        if k in d:
            s[k] = d[k]
    try:
        SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    except Exception as exc:
        print("[settings] 保存失败:", exc, flush=True)
    return s


class Recorder:
    """PC 侧数采记录：把转给机器人的控制指令按会话落盘成 JSONL。

    只记录下行的控制指令（grab/delta/gripper/head/lift/chassis/...），
    不存视频；视频由相机帧实时显示，需要的话后续再存帧。
    """

    def __init__(self) -> None:
        self.on = False
        self.dir: Path | None = None
        self.fh = None
        self.n = 0
        self.t0 = 0.0
        self.meta: dict = {}

    def start(self, project: str, settings: dict) -> dict:
        self.stop()
        ts = time.strftime("%Y%m%d-%H%M%S")
        base = Path(settings.get("path") or REC_DIR)
        self.dir = base / (project or "demo") / ts
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta = {"project": project, "started": ts, "settings": settings}
        self.fh = (self.dir / "commands.jsonl").open("w", encoding="utf-8")
        self.on = True
        self.n = 0
        self.t0 = time.time()
        print(f"[rec] 开始 -> {self.dir}", flush=True)
        return {"ok": True, "dir": str(self.dir)}

    def write(self, m: dict) -> None:
        if not self.on or self.fh is None:
            return
        try:
            self.fh.write(json.dumps({"t": round(time.time() - self.t0, 4), "m": m},
                                     ensure_ascii=False) + "\n")
            self.n += 1
        except Exception:
            pass

    def stop(self, extra: dict | None = None) -> dict:
        if not self.on:
            return {"ok": False, "reason": "not recording"}
        self.on = False
        if self.fh:
            try:
                self.fh.close()
            except Exception:
                pass
            self.fh = None
        if self.dir:
            meta = dict(self.meta, frames=self.n,
                        duration=round(time.time() - self.t0, 2),
                        stopped=time.strftime("%Y%m%d-%H%M%S"))
            if extra:
                meta.update(extra)
            try:
                (self.dir / "meta.json").write_text(
                    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        print(f"[rec] 结束, {self.n} 帧", flush=True)
        return {"ok": True, "frames": self.n, "dir": str(self.dir)}


def list_recordings() -> list:
    out = []
    base = Path(load_settings().get("path") or REC_DIR)
    if not base.is_dir():
        return out
    for proj in sorted(base.iterdir()):
        if not proj.is_dir():
            continue
        for d in sorted(proj.iterdir(), reverse=True):
            if not d.is_dir():
                continue
            meta = {}
            try:
                meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            except Exception:
                pass
            try:
                size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            except OSError:
                size = 0
            out.append({"name": f"{proj.name}/{d.name}", "project": proj.name,
                        "dir": d.name, "size": size,
                        "frames": meta.get("frames"), "duration": meta.get("duration"),
                        "started": meta.get("started", d.name)})
    return out


# ---------------------------------------------------------------- 构建号

def build_id(path: Path) -> str:
    """用 mtime+size 当构建号: 文件一改就变, 页面据此自动重载。"""
    try:
        st = path.stat()
        return f"{st.st_mtime_ns}-{st.st_size}"
    except OSError:
        return "0-0"


# ---------------------------------------------------------------- 诊断日志

def _log_diag(m: dict) -> None:
    """打印页面回传的手柄诊断 (一行一条, 便于肉眼比对)。"""
    bits = []
    for s in (m.get("srcs") or []):
        hand_tag = "[hand]" if s.get("hand") else ""
        bits.append(
            f"{s.get('h')}{hand_tag} "
            f"pad={s.get('pad')} map={s.get('map')} "
            f"ax={s.get('ax')} bt={s.get('bt')}"
        )

    inp_json = json.dumps(m.get("inp"), separators=(",", ":"))
    err_part = f"  ERR={str(m.get('err'))[:180]}" if m.get("err") else ""

    print(
        f"[diag] v={m.get('v')} inXR={m.get('inXR')} step={m.get('step')} "
        f"ref={m.get('ref')} anchor={m.get('anchor')} frames={m.get('frames')} "
        f"got={m.get('got')} cam={m.get('cam')} inp={inp_json}{err_part}",
        flush=True,
    )
    if bits:
        print("       " + " ; ".join(bits), flush=True)


async def _ws_send(ws, text: str) -> None:
    """每个客户端一条发送锁: _run 广播和 ws_handler 的本地消息不能并发 send_str。"""
    lock = getattr(ws, "_dsh_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        ws._dsh_lock = lock
    async with lock:
        await ws.send_str(text)


# ---------------------------------------------------------------- 到机器人的转发

class TcpForwarder:
    """维护到机器人的 TCP 长连接, 并把回传行广播给所有 WS 客户端。"""
    # 面向机器人是客户端，面向页面是服务端

    def __init__(self, target: str) -> None:
        host, _, port = target.partition(":")
        self.addr = (host or "127.0.0.1", int(port or 9200))
        self.writer: asyncio.StreamWriter | None = None             # 保存当前 TCP 连接的写端对象
        self.clients: set[web.WebSocketResponse] = set()            # 所有活跃的 WebSocket 连接 
        # 运行统计数据
        self.stats = {"tcp_connected": False, "sent": 0, "fail": 0,"ws_clients": 0, "status_rx": 0, "last_hz": 0.0}
        self._task: asyncio.Task | None = None                      # 保存后台 TCP 守护任务的句柄，方便停止服务时取消。
        self.init_lines: dict[str, bytes] = {}                      # cam -> H.264 init 段(JSON行)
        self.init_buf: dict[str, bytes] = {}                        # cam -> 累积中的 init 字节
        # 每客户端一个独立发送队列 + 发送任务:
        # 之前 _broadcast 里串行 await ws.send_str, 一个慢客户端(比如 PC 控制台
        # 软解三路) 会把整个读循环堵死 —— 机器人 TCP 发送缓冲被填满, 所有客户端
        # 一起没画面。现在读取只入队, 慢客户端只丢自己的旧视频。
        self.queues: dict[web.WebSocketResponse, asyncio.Queue] = {}
        self.pumps: dict[web.WebSocketResponse, asyncio.Task] = {}
        # 新连接/丢包后必须等下一个 moof（分片起点）再开始转发该路视频:
        # 否则客户端可能从分片中间（缺 moof 头的裸 mdat 负载）开始收流,
        # Chromium MSE 报 "RunSegmentParserLoop: stream parsing failed"。
        self.primed: dict[web.WebSocketResponse, set] = {}          # ws -> 已对齐的 cam 集合
        self.has_init: dict[web.WebSocketResponse, set] = {}        # ws -> 已收到 init 的 cam 集合

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="robot-tcp")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._close_writer()

    def _close_writer(self) -> None:
        writer, self.writer = self.writer, None
        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass

    # ---- 与机器人 ----
    async def _run(self) -> None:
        while True:
            try:
                # 默认 64KB 行上限太小: 1080p 关键帧的 base64 行会超, readline() 直接抛错
                reader, writer = await asyncio.open_connection(
                    *self.addr, limit=8 * 1024 * 1024)
            except OSError:
                self.stats["tcp_connected"] = False
                await asyncio.sleep(1.0)
                continue

            self.writer = writer
            self.stats["tcp_connected"] = True
            # 桥接重启后是新的编码流, 旧 init 段必须丢掉
            self.init_lines.clear()
            self.init_buf.clear()
            print(f"[tcp] 已连接机器人 {self.addr[0]}:{self.addr[1]}", flush=True)
            # 桥接重连后同步一次锁定状态, 否则桥接不知道控制台的 arm_lock
            _ls = load_settings()
            self.send(json.dumps({"type": "arm_lock",
                                  "on": _ls["arm_lock"]}).encode())
            try:
                while True:
                    # 收发数据部分，等待收reader数据，然后广播给websocket客户端
                    line = await reader.readline()
                    if not line:
                        break
                    self.stats["status_rx"] += 1
                    self._cache_init(line)
                    await self._broadcast(line)
            except Exception:
                pass
            finally:
                self.stats["tcp_connected"] = False
                self._close_writer()
                print(f"[tcp] 与机器人断开, 1s 后重连", flush=True)

            await asyncio.sleep(1.0)

    async def _broadcast(self, line: bytes) -> None:
        """把机器人回传的状态行放进每个客户端各自的队列 (绝不在这里 await 发送)。"""
        if not self.clients:
            return
        text = line.decode("utf-8", "replace")
        # 解析一次本行是不是 H.264 分片/init, 供下面按客户端做对齐判断
        info = None
        try:
            m = json.loads(line)
        except Exception:
            m = None
        if isinstance(m, dict) and m.get("type") == "h264":
            try:
                raw = base64.b64decode(m.get("data") or "")
            except Exception:
                return
            info = {"cam": m.get("cam") or "?",
                    "init": b"avcC" in raw,
                    "start": raw[4:8] == b"moof"}
        for ws in list(self.clients):
            q = self.queues.get(ws)
            if q is None:
                continue
            if info is not None:
                cam = info["cam"]
                primed = self.primed.setdefault(ws, set())
                inited = self.has_init.setdefault(ws, set())
                if info["init"]:
                    if cam in inited:
                        # 机器人重连后来了新 init: 必须把它转发给客户端,
                        # 页面凭它重建 MSE 解码器; 同时清掉对齐标记, 等下一个 moof 再恢复。
                        primed.discard(cam)
                        self.stats["resync"] = self.stats.get("resync", 0) + 1
                    else:
                        inited.add(cam)
                elif cam not in primed:
                    if not info["start"]:
                        self.stats["skipped"] = self.stats.get("skipped", 0) + 1
                        continue
                    primed.add(cam)
            try:
                q.put_nowait(text)
            except asyncio.QueueFull:
                # 慢客户端: 丢最旧的一条, 保证它不拖累别人。
                # 丢包后该客户端的分片连续性已断, 等下一个 moof 重新对齐。
                self.stats["drop"] = self.stats.get("drop", 0) + 1
                self.primed[ws] = set()
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                if info is not None:
                    # 当前视频行也不推, 等下一个 moof 再恢复
                    continue
                try:
                    q.put_nowait(text)
                except asyncio.QueueFull:
                    pass
        self.stats["ws_clients"] = len(self.clients)

    async def _pump(self, ws, q: asyncio.Queue) -> None:
        """一个客户端一个发送协程: 只阻塞自己。"""
        try:
            while True:
                text = await q.get()
                await _ws_send(ws, text)
        except (asyncio.CancelledError, Exception):
            pass

    def new_client(self, ws) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        self.queues[ws] = q
        self.primed[ws] = set()
        self.has_init[ws] = set()
        self.pumps[ws] = asyncio.create_task(self._pump(ws, q), name="ws-pump")
        return q

    def detach(self, ws) -> None:
        self.clients.discard(ws)
        self.queues.pop(ws, None)
        self.primed.pop(ws, None)
        self.has_init.pop(ws, None)
        task = self.pumps.pop(ws, None)
        if task is not None:
            task.cancel()
        self.stats["ws_clients"] = len(self.clients)

    def _cache_init(self, line: bytes) -> None:
        """缓存 H.264 的 init 段（ftyp+moov，跨多个 chunk），新浏览器连上时补发。"""
        try:
            m = json.loads(line)
        except Exception:
            return
        if m.get("type") != "h264":
            return
        cam = m.get("cam") or "?"
        if cam in self.init_lines:
            return
        try:
            raw = base64.b64decode(m.get("data") or "")
        except Exception:
            return
        buf = self.init_buf.get(cam, b"") + raw
        self.init_buf[cam] = buf
        if b"avcC" in buf and len(buf) <= 512 * 1024:
            self.init_lines[cam] = (json.dumps(
                {"type": "h264", "cam": cam,
                 "data": base64.b64encode(buf).decode()}) + "\n").encode()

    async def broadcast(self, text: str) -> None:
        """给所有 WS 客户端发一条本地消息（头显/控制台同步用）。"""
        await self._broadcast(text.encode())

    # ---- 页面 -> 机器人 发送指令 ----
    def send(self, payload: bytes) -> bool:
        writer = self.writer
        if writer is None or writer.is_closing():
            self.stats["fail"] += 1
            return False
        try:
            writer.write(payload if payload.endswith(b"\n") else payload + b"\n")
            self.stats["sent"] += 1
            return True
        except Exception:
            self.stats["fail"] += 1
            self._close_writer()
            return False

    async def zero(self) -> None:
        """页面关闭: 立刻下发零速度, 不等待机器人看门狗。"""
        writer = self.writer
        if writer is None or writer.is_closing():
            return
        try:
            writer.write(ZERO_JSON)
        except Exception:
            pass

    def snapshot(self) -> dict:
        d = dict(self.stats)
        d["tcp_target"] = f"{self.addr[0]}:{self.addr[1]}"
        return d


# ---------------------------------------------------------------- HTTP 路由

async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    """WebSocket: 页面 <-> 机器人。"""
    fwd: TcpForwarder = request.app["forwarder"]
    rec: Recorder = request.app["recorder"]
    ws = web.WebSocketResponse(heartbeat=30.0)
    await ws.prepare(request)

    # 每客户端独立队列: 先入队首包, 再加入广播集合
    q = fwd.new_client(ws)
    fwd.clients.add(ws)
    fwd.stats["ws_clients"] = len(fwd.clients)
    print("[ws] %s 已连接" % request.remote, flush=True)
    # 连上就同步一次头部控制模式（头显/手柄）和语音提醒配置
    q.put_nowait(json.dumps({"type": "head_mode",
                             "mode": load_settings()["head_mode"]}))
    _vs = load_settings()
    q.put_nowait(json.dumps({"type": "voice_cfg", "on": _vs["voice_on"],
                             "volume": _vs["voice_volume"]}))
    q.put_nowait(json.dumps({"type": "arm_cfg",
                             "lock": _vs["arm_lock"],
                             "precision": _vs["precision"],
                             "grip_close": _vs["grip_close"],
                             "grip_threshold": _vs["grip_threshold"]}))
    q.put_nowait(json.dumps({"type": "xr_mode",
                             "mode": request.app.get("xr_mode", "idle")}))
    # 补发 H.264 init 段（mp4mux 只发一次，晚连的页面否则没有 moov）
    for cam, line in list(fwd.init_lines.items()):
        q.put_nowait(line.decode("utf-8", "replace"))
        fwd.has_init.setdefault(ws, set()).add(cam)

    window_start, window_n = time.time(), 0
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                payload = msg.data.encode()
            elif msg.type == WSMsgType.BINARY:
                payload = msg.data
            elif msg.type == WSMsgType.ERROR:
                break
            else:
                continue

            # 诊断回传只打印, 不转发
            try:
                m = json.loads(payload)
            except (ValueError, UnicodeDecodeError):
                m = None
            if isinstance(m, dict) and m.get("type") == "diag":
                _log_diag(m)
                continue

            # XR 的接管状态: 只用于控制台判断"锁定只能在未激活态切换",
            # 不往机器人转发 (桥接不认识这个类型)。
            if isinstance(m, dict) and m.get("type") == "mode":
                md = m.get("mode")
                if md in ("idle", "takeover", "paused"):
                    request.app["xr_mode"] = md
                    request.app["xr_mode_ws"] = ws
                    await fwd.broadcast(json.dumps(
                        {"type": "xr_mode", "mode": md}))
                continue

            fwd.send(payload)
            if isinstance(m, dict):
                rec.write(m)          # 数采: 记录下行的控制指令

            # 每秒回一条 relay 帧, 汇报上行频率
            window_n += 1
            now = time.time()
            if now - window_start >= 1.0:
                hz = round(window_n / (now - window_start), 1)
                fwd.stats["last_hz"] = hz
                window_start, window_n = now, 0
                try:
                    q.put_nowait(json.dumps(
                        {"type": "relay", "hz": hz, **fwd.snapshot()}))
                except asyncio.QueueFull:
                    pass
    except Exception:
        pass
    finally:
        fwd.detach(ws)
        print("[ws] %s 已断开" % request.remote, flush=True)
        # XR 页面断开: 状态回到 idle, 避免控制台的锁定开关一直被禁用
        if request.app.get("xr_mode_ws") is ws:
            request.app["xr_mode"] = "idle"
            request.app["xr_mode_ws"] = None
            try:
                await fwd.broadcast(json.dumps(
                    {"type": "xr_mode", "mode": "idle"}))
            except Exception:
                pass
        if not fwd.clients:
            await fwd.zero()

    return ws


async def xr_handler(request: web.Request) -> web.Response:
    f = WEB / "xr.html"
    if not f.is_file():
        raise web.HTTPNotFound()
    body = f.read_bytes().replace(b"__BUILD__", build_id(f).encode())
    return web.Response(body=body, content_type="text/html",
                        headers={"Cache-Control": "no-store"})


async def version_handler(request: web.Request) -> web.Response:
    return web.json_response({"v": build_id(WEB / "xr.html")},
                             headers={"Cache-Control": "no-store"})


async def stats_handler(request: web.Request) -> web.Response:
    fwd: TcpForwarder = request.app["forwarder"]
    return web.json_response(fwd.snapshot(), headers={"Cache-Control": "no-store"})


async def root_handler(request: web.Request) -> web.Response:
    # 主页面 = PC 控制台
    raise web.HTTPFound("/console")


async def console_handler(request: web.Request) -> web.Response:
    f = WEB / "console.html"
    if not f.is_file():
        raise web.HTTPNotFound()
    body = f.read_bytes().replace(b"__BUILD__", build_id(f).encode())
    return web.Response(body=body, content_type="text/html",
                        headers={"Cache-Control": "no-store"})


async def settings_get(request: web.Request) -> web.Response:
    return web.json_response(load_settings(), headers={"Cache-Control": "no-store"})


async def settings_post(request: web.Request) -> web.Response:
    try:
        data = await request.json()
    except Exception:
        data = {}
    return web.json_response(save_settings(data if isinstance(data, dict) else {}))


async def state_handler(request: web.Request) -> web.Response:
    fwd: TcpForwarder = request.app["forwarder"]
    rec: Recorder = request.app["recorder"]
    return web.json_response({
        "stats": fwd.snapshot(),
        "settings": load_settings(),
        "mode": request.app.get("xr_mode", "idle"),
        "recording": {"on": rec.on, "frames": rec.n,
                      "dir": str(rec.dir) if rec.dir else None},
        "bag": {"on": request.app["bag"].on, "name": request.app["bag"].name},
    }, headers={"Cache-Control": "no-store"})


async def recordings_list_handler(request: web.Request) -> web.Response:
    return web.json_response({"items": list_recordings()})


async def recordings_delete_handler(request: web.Request) -> web.Response:
    name = request.match_info.get("name", "")
    base = Path(load_settings().get("path") or REC_DIR).resolve()
    target = (base / name).resolve()
    if not str(target).startswith(str(base) + os.sep) or not target.is_dir():
        raise web.HTTPNotFound()
    try:
        meta = json.loads((target / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        meta = {}
    bname = meta.get("bag_name")
    if bname:
        try:
            await asyncio.to_thread(request.app["bag"].delete, bname)
        except Exception:
            pass
    try:
        shutil.rmtree(target)
    except Exception as exc:
        raise web.HTTPBadRequest(text=str(exc))
    return web.json_response({"ok": True, "deleted": name})


async def _stop_recording(app: web.Application, reason: str = "",
                          discard: bool = False) -> dict:
    """停止官方录包 + PC 指令录制, 下载 tar 到 PC, 写 meta。"""
    async with app["rec_lock"]:
        sess = app.get("rec_session")
        if not sess:
            return {"ok": False, "reason": "not recording"}
        rec: Recorder = app["recorder"]
        bag: OfficialBag = app["bag"]
        # 先广播"正在保存"：页面 HUD / 控制台立刻切换状态，但请求要等真正落盘/下载完成
        try:
            await app["forwarder"].broadcast(json.dumps(
                {"type": "rec_state", "on": False, "saving": True,
                 "dir": sess["dir"], "reason": reason}))
        except Exception:
            pass
        info = await asyncio.to_thread(bag.stop)
        dl: dict = {}
        ready: dict = {}
        robot_bag = ""
        if info.get("name"):
            ready = await asyncio.to_thread(bag.wait_ready, info["name"], 60.0)
            robot_bag = (ready.get("tar")
                         or "/home/xr/bagfiles/bags_local/%s.tar" % info["name"])
            if sess.get("download") and ready.get("ok") and not discard:
                # 丢弃不需要 PC 副本: 之前会先下载整个 tar 再删除, 白等一次 SFTP。
                dl = await asyncio.to_thread(
                    bag.download, info["name"], Path(sess["dir"]), 60.0)
        if discard and info.get("name"):
            try:
                await asyncio.to_thread(bag.delete, info["name"])
            except Exception:
                pass
        app["rec_session"] = None
        extra = {
            "bag_name": info.get("name", ""),
            "bag_duration": info.get("duration"),
            "bag_download": dl.get("tar", "") if dl.get("ok") else "",
            "bag_size": dl.get("size") or ready.get("size"),
            "bag_error": dl.get("error", "") or ready.get("error", ""),
            "bag_complete": (dl.get("complete") if dl
                             else bool(ready.get("ok"))),
            "bag_stop_res": info.get("res"),
            "bag_stop_error": info.get("error", ""),
            "robot_bag": dl.get("remote", "") or robot_bag,
            "stop_reason": reason,
        }
        if info.get("duration") is not None:
            extra["duration"] = info.get("duration")
        out = rec.stop(extra=extra)
        out["dir"] = sess["dir"]
        out["bag"] = extra
        if discard:
            shutil.rmtree(sess["dir"], ignore_errors=True)
            out["discarded"] = True
        try:
            await app["forwarder"].broadcast(json.dumps(
                {"type": "rec_state", "on": False, "saving": False,
                 "frames": out.get("frames", 0),
                 "dir": sess["dir"], "reason": reason}))
        except Exception:
            pass
        return out


async def action_handler(request: web.Request) -> web.Response:
    fwd: TcpForwarder = request.app["forwarder"]
    rec: Recorder = request.app["recorder"]
    try:
        data = await request.json()
    except Exception:
        data = {}
    action = data.get("action")

    if action in ("reset", "to_safe", "estop"):
        mtype = {"reset": "reset", "to_safe": "to_safe", "estop": "stop"}[action]
        fwd.send(json.dumps({"type": mtype}).encode())
        # 头部与机械臂解耦: reset / to_safe 只动机械臂, 不再广播 head_reset,
        # 头显页的头部基准由页面自己维护 (接管时建立、回零完成后重建)。
        # 通知所有页面释放离合: 头显/键盘都不再控制
        await fwd.broadcast(json.dumps({"type": "release_all", "reason": action}))
        return web.json_response({"ok": True, "action": action})

    if action == "head_mode":
        mode = data.get("mode")
        if mode not in ("headset", "stick"):
            raise web.HTTPBadRequest(text="mode must be headset|stick")
        save_settings({"head_mode": mode})
        await fwd.broadcast(json.dumps({"type": "head_mode", "mode": mode}))
        return web.json_response({"ok": True, "head_mode": mode})

    if action == "arm_cfg":
        cur = load_settings()
        lock = bool(data["lock"]) if "lock" in data else bool(cur["arm_lock"])
        if "precision" in data:
            precision = bool(data["precision"])
        elif lock and not bool(cur["arm_lock"]):
            # 打开腕部锁定时默认打开精准控制模式；页面随后可手动关闭。
            precision = True
        else:
            precision = bool(cur.get("precision", False))
        try:
            gc = float(data.get("grip_close", cur["grip_close"]))
        except (TypeError, ValueError):
            gc = cur["grip_close"]
        try:
            gt = float(data.get("grip_threshold", cur["grip_threshold"]))
        except (TypeError, ValueError):
            gt = cur["grip_threshold"]
        gc = max(0.0, min(1.5, gc))
        gt = max(0.05, min(0.95, gt))
        lock_changed = (lock != bool(cur["arm_lock"]))
        if not lock:
            precision = False
        mode = request.app.get("xr_mode", "idle")
        if lock_changed and mode not in ("idle", None):
            return web.json_response(
                {"ok": False, "error": "锁定只能在未激活态切换"},
                status=400)
        save_settings({"arm_lock": lock, "precision": precision,
                       "grip_close": gc, "grip_threshold": gt})
        await fwd.broadcast(json.dumps(
            {"type": "arm_cfg", "lock": lock, "precision": precision,
             "grip_close": gc, "grip_threshold": gt}))
        if lock_changed:
            fwd.send(json.dumps({"type": "arm_lock", "on": lock}).encode())
        return web.json_response({"ok": True, "lock": lock,
                                  "precision": precision,
                                  "grip_close": gc,
                                  "grip_threshold": gt})

    if action == "voice_cfg":
        on = bool(data.get("on", True))
        try:
            vol = float(data.get("volume", 0.8))
        except (TypeError, ValueError):
            vol = 0.8
        vol = max(0.0, min(1.0, vol))
        save_settings({"voice_on": on, "voice_volume": vol})
        await fwd.broadcast(json.dumps(
            {"type": "voice_cfg", "on": on, "volume": vol}))
        return web.json_response({"ok": True, "on": on, "volume": vol})

    if action == "pick_folder":
        # 目录选择框只能在 relay 所在 PC 上弹; 头显/局域网其他设备拒绝
        if not _is_local_request(request.remote or ""):
            raise web.HTTPForbidden(text="选择文件夹只允许在 relay 所在电脑上操作")
        path = await asyncio.to_thread(pick_folder)
        return web.json_response({"ok": bool(path), "path": path})

    if action == "record_start":
        app = request.app
        async with app["rec_lock"]:
            if app.get("rec_session"):
                raise web.HTTPBadRequest(text="already recording")
            picked = {k: data[k] for k in ("project", "path", "width",
                                           "bitrate") if k in data}
            s = save_settings(picked)
            rec.start(s["project"], s)
            try:
                binfo = await asyncio.to_thread(app["bag"].start, s["project"])
            except Exception as exc:
                rec.stop()
                shutil.rmtree(rec.dir, ignore_errors=True)
                raise web.HTTPBadRequest(text="官方录包启动失败: %s" % exc)
            app["rec_session"] = {"settings": s, "dir": str(rec.dir),
                                  "bag": binfo["name"],
                                  "download": bool((s.get("path") or "").strip())}
            fwd.send(json.dumps({"type": "cam_cfg",
                                 "w": s["width"],
                                 "bitrate": s["bitrate"]}).encode())
        await fwd.broadcast(json.dumps(
            {"type": "rec_state", "on": True, "frames": 0, "saving": False,
             "dir": str(rec.dir), "bag": binfo["name"]}))
        return web.json_response({"ok": True, "dir": str(rec.dir),
                                  "bag": binfo["name"], "recording": True,
                                  "download": app["rec_session"]["download"]})

    if action == "record_stop":
        return web.json_response(await _stop_recording(request.app))

    if action == "record_discard":
        return web.json_response(await _stop_recording(
            request.app, reason="discard", discard=True))

    if action == "cam_cfg":
        picked = {k: data[k] for k in ("width", "bitrate") if k in data}
        s = save_settings(picked)
        fwd.send(json.dumps({"type": "cam_cfg",
                             "w": s["width"], "bitrate": s["bitrate"]}).encode())
        return web.json_response({"ok": True})

    if action.startswith("nav_"):
        nav = request.app["nav"]
        try:
            if action == "nav_maps":
                res = await asyncio.to_thread(nav.maps)
            elif action == "nav_map":
                res = await asyncio.to_thread(
                    nav.map_info, str(data.get("map") or ""))
            elif action == "nav_points":
                res = await asyncio.to_thread(
                    nav.points, str(data.get("map") or ""))
            elif action == "nav_start_map":
                res = await asyncio.to_thread(nav.start_mapping)
            elif action == "nav_stop_map":
                res = await asyncio.to_thread(nav.stop_mapping)
            elif action == "nav_save_map":
                res = await asyncio.to_thread(
                    nav.save_map, str(data.get("name") or ""))
            elif action == "nav_cancel_map":
                res = await asyncio.to_thread(nav.cancel_mapping)
            elif action == "nav_loc":
                mode = int(data.get("mode", 0))
                if mode:
                    res = await asyncio.to_thread(
                        nav.start_global_local, str(data.get("map") or ""))
                else:
                    res = await asyncio.to_thread(nav.switch_localization, 0)
            elif action == "nav_record_point":
                res = await asyncio.to_thread(
                    nav.record_point, data.get("type", 1),
                    str(data.get("name") or ""))
            elif action == "nav_record_pose":
                res = await asyncio.to_thread(
                    nav.record_pose, str(data.get("map") or ""),
                    str(data.get("name") or ""),
                    data.get("x", 0), data.get("y", 0), data.get("yaw", 0))
            elif action == "nav_delete_point":
                res = await asyncio.to_thread(
                    nav.delete_point, str(data.get("map") or ""),
                    str(data.get("name") or ""), data.get("type", 1))
            elif action == "nav_go":
                res = await asyncio.to_thread(
                    nav.go, data.get("type", 1), data.get("x", 0),
                    data.get("y", 0), data.get("yaw", 0))
            elif action == "nav_pause":
                res = await asyncio.to_thread(nav.pause_nav)
            elif action == "nav_resume":
                res = await asyncio.to_thread(nav.resume_nav)
            elif action == "nav_stop":
                res = await asyncio.to_thread(nav.stop_nav)
            else:
                res = {"ok": False, "error": "unknown nav action"}
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}
        return web.json_response(res)

    raise web.HTTPBadRequest(text="unknown action")


async def static_handler(request: web.Request) -> web.Response:
    rel = request.match_info.get("path", "")
    if not rel:
        raise web.HTTPNotFound()
    f = (WEB / rel).resolve()
    if not str(f).startswith(str(WEB.resolve())) or not f.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(f, headers={"Cache-Control": "no-store"})


async def voice_handler(request: web.Request) -> web.Response:
    """语音提醒 wav: ROOT/voice_zh_final/ 下的文件 (禁止路径逃逸)。"""
    name = request.match_info.get("name", "")
    root = VOICE_DIR.resolve()
    f = (VOICE_DIR / name).resolve()
    if not str(f).startswith(str(root) + os.sep) or not f.is_file():
        raise web.HTTPNotFound()
    # no-store: 替换 voice_zh_final 里的同名 wav 后, 刷新页面就能拿到新文件
    return web.FileResponse(f, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- 导航实时状态
NAV_TOPICS = [
    ("/tracked_pose", "geometry_msgs/msg/PoseStamped"),
    ("/local_nav/system_status", "protocol/msg/LocalNavStatus"),
    ("/navigation/status", "nav2_msgs/msg/NavigationStatus"),
    ("/plan", "nav_msgs/msg/Path"),
    ("/optimal_trajectory", "nav_msgs/msg/Path"),
    ("/local_nav/algorith_module_state", "protocol/msg/ModuleState"),
    ("/localization_feedback_status", "protocol/msg/LocalizationFeedbackStatus"),
    ("/trajectory_rewind/status", "protocol/msg/RewindStatus"),
]


def _nav_message(topic: str, d: dict):
    if topic == "/tracked_pose":
        p = (d.get("pose") or {}).get("position") or {}
        q = (d.get("pose") or {}).get("orientation") or {}
        return {"type": "nav_pose", "x": float(p.get("x", 0.0)),
                "y": float(p.get("y", 0.0)), "yaw": _quat_yaw(q)}
    if topic == "/local_nav/system_status":
        return {"type": "nav_sys", "code": d.get("status_code"),
                "text": d.get("status_string", "")}
    if topic == "/navigation/status":
        return {"type": "nav_nav2", "status": d.get("status"),
                "feedback": d.get("feedback"), "message": d.get("message", "")}
    if topic in ("/plan", "/optimal_trajectory"):
        poses = []
        for ps in (d.get("poses") or []):
            p = ((ps.get("pose") or {}).get("position") or {})
            poses.append([round(float(p.get("x", 0.0)), 3),
                          round(float(p.get("y", 0.0)), 3)])
        return {"type": "nav_plan" if topic == "/plan" else "nav_local_plan",
                "poses": poses}
    if topic == "/local_nav/algorith_module_state":
        return {"type": "nav_modules",
                "localization": d.get("localization_module_state"),
                "navigation": d.get("navigation_module_state"),
                "perception": d.get("perception_module_state")}
    if topic == "/localization_feedback_status":
        return {"type": "nav_loc", "mode": d.get("localization_mode"),
                "status": d.get("status")}
    if topic == "/trajectory_rewind/status":
        return {"type": "nav_rewind", "state": d.get("state"),
                "rewound": d.get("rewound_seconds"),
                "available": d.get("available_seconds"),
                "fault": d.get("fault_code")}
    return None


async def nav_subscriber(app: web.Application) -> None:
    """订阅导航相关 ROS2 话题并转发给页面 (rosbridge :9090)。"""
    url = "ws://%s:9090" % app.get("nav_host", "127.0.0.1")
    last: dict = {}
    while True:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(url, heartbeat=20) as ws:
                    for topic, mtype in NAV_TOPICS:
                        try:
                            await ws.send_json({"op": "subscribe",
                                                "id": "nav:" + topic,
                                                "topic": topic,
                                                "type": mtype})
                        except Exception:
                            pass
                    async for msg in ws:
                        if msg.type != WSMsgType.TEXT:
                            continue
                        try:
                            m = json.loads(msg.data)
                        except Exception:
                            continue
                        if m.get("op") != "publish":
                            continue
                        topic, d = m.get("topic"), m.get("msg") or {}
                        now = time.time()
                        gap = (0.05 if topic == "/tracked_pose"
                               else 0.2 if topic in ("/plan", "/optimal_trajectory")
                               else 0.0)
                        if gap and now - last.get(topic, 0.0) < gap:
                            continue
                        last[topic] = now
                        try:
                            payload = _nav_message(topic, d)
                        except Exception:
                            payload = None
                        if not payload:
                            continue
                        try:
                            await app["forwarder"].broadcast(json.dumps(payload))
                        except Exception:
                            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print("[nav] subscriber: %s %s" % (type(exc).__name__, str(exc)[:120]),
                  flush=True)
        await asyncio.sleep(2.0)


def create_app(tcp_target: str) -> web.Application:
    app = web.Application()
    app["forwarder"] = TcpForwarder(tcp_target)
    app["recorder"] = Recorder()
    host = (tcp_target.partition(":")[0] or "127.0.0.1")
    app["bag"] = OfficialBag(host)
    app["nav"] = NavClient(host)
    app["nav_host"] = host
    app["nav_task"] = None
    app["rec_lock"] = asyncio.Lock()
    app["rec_session"] = None
    app["xr_mode"] = "idle"
    app["xr_mode_ws"] = None

    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/version", version_handler)
    app.router.add_get("/stats", stats_handler)
    app.router.add_get("/api/state", state_handler)
    app.router.add_get("/api/settings", settings_get)
    app.router.add_post("/api/settings", settings_post)
    app.router.add_get("/api/recordings", recordings_list_handler)
    app.router.add_delete("/api/recordings/{name:.+}", recordings_delete_handler)
    app.router.add_post("/api/action", action_handler)
    app.router.add_get("/voice/{name:.+}", voice_handler)
    app.router.add_get("/console", console_handler)
    app.router.add_get("/xr", xr_handler)
    app.router.add_get("/xr.html", xr_handler)
    app.router.add_get("/", root_handler)
    app.router.add_get("/index.html", root_handler)
    app.router.add_get("/{path:.*}", static_handler)     # 必须最后

    async def _startup(_app: web.Application) -> None:
        _app["forwarder"].start()
        _app["nav_task"] = asyncio.create_task(nav_subscriber(_app),
                                               name="nav-subscriber")

    async def _cleanup(_app: web.Application) -> None:
        task = _app.get("nav_task")
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        await _app["forwarder"].stop()

    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    return app


# ---------------------------------------------------------------- 证书

def local_ip() -> str:
    """取本机在局域网里的地址 (不真的发包)。"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.40.10", 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ---------------------------------------------------------------- 选择文件夹

def _pick_folder_tk(out_path: str) -> None:
    """子进程里弹 tkinter 的原生目录选择框, 结果写到 out_path (取消=空)。"""
    script = (
        "import sys, tkinter as tk\n"
        "from tkinter import filedialog\n"
        "r = tk.Tk()\n"
        "r.withdraw()\n"
        "r.attributes('-topmost', True)\n"
        "p = filedialog.askdirectory(parent=r, title='选择副本保存文件夹', mustexist=True)\n"
        "open(sys.argv[1], 'w', encoding='utf-8').write(p or '')\n"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    subprocess.run([sys.executable, "-c", script, out_path],
                   timeout=300, creationflags=flags,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _pick_folder_ps(out_path: str) -> None:
    """Windows 兜底: PowerShell 的 FolderBrowserDialog。"""
    script = (
        "Add-Type -AssemblyName System.Windows.Forms\n"
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog\n"
        "$d.Description = '选择副本保存文件夹'\n"
        "$d.ShowNewFolderButton = $true\n"
        "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {\n"
        "  [System.IO.File]::WriteAllText($env:QUEST_PICK_OUT, $d.SelectedPath)\n"
        "}\n"
    )
    env = dict(os.environ, QUEST_PICK_OUT=out_path)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script],
                   timeout=300, env=env, creationflags=flags,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def pick_folder() -> str:
    """同步: 弹目录选择框, 返回绝对路径 (取消/失败返回 "")。在 to_thread 里调用。"""
    fd, tmp = tempfile.mkstemp(prefix="quest_pick_", suffix=".txt")
    os.close(fd)
    try:
        try:
            _pick_folder_tk(tmp)
        except Exception as exc:
            print("[pick] tkinter 失败: %s" % exc, flush=True)
        path = Path(tmp).read_text(encoding="utf-8-sig").strip()
        if not path and os.name == "nt":
            try:
                _pick_folder_ps(tmp)
            except Exception as exc:
                print("[pick] powershell 失败: %s" % exc, flush=True)
            path = Path(tmp).read_text(encoding="utf-8-sig").strip()
        return path
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _is_local_request(remote: str) -> bool:
    """目录选择框只能在 relay 所在 PC 上弹出, 拒绝头显/局域网其他设备。"""
    remote = (remote or "").strip()
    if remote.startswith("::ffff:"):
        remote = remote[7:]
    if not remote:
        return False
    if remote.startswith("127.") or remote in ("::1", "localhost"):
        return True
    try:
        import socket
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if info[4][0] == remote:
                return True
    except OSError:
        pass
    return remote == local_ip()


def _gen_cert_python(cert: Path, key: Path, ip: str) -> bool:
    """用 cryptography 库直接签自签证书。

    不走 openssl 命令行 —— 本机 OPENSSL_CONF 指向了不存在的路径,
    只要 fork openssl 就会报 BIO_new_file 失败。
    """
    try:
        import datetime
        import ipaddress

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except Exception as exc:
        print("[cert] cryptography 不可用: %s" % exc, flush=True)
        return False

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ip)])
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (x509.CertificateBuilder()
               .subject_name(name).issuer_name(name)
               .public_key(priv.public_key())
               .serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(days=1))
               .not_valid_after(now + datetime.timedelta(days=3650))
               .add_extension(x509.SubjectAlternativeName([
                   x509.DNSName("localhost"),
                   x509.IPAddress(ipaddress.ip_address(ip)),
               ]), critical=False)
               # Android/Quest 的证书校验比桌面严格, 补上这些扩展少一个变量
               .add_extension(x509.ExtendedKeyUsage([
                   x509.oid.ExtendedKeyUsageOID.SERVER_AUTH,
               ]), critical=False)
               .add_extension(x509.KeyUsage(
                   digital_signature=True, content_commitment=False,
                   key_encipherment=True, data_encipherment=False,
                   key_agreement=False, key_cert_sign=False,
                   crl_sign=False, encipher_only=False, decipher_only=False,
               ), critical=True)
               .add_extension(x509.BasicConstraints(ca=False, path_length=None),
                              critical=True))
    cert_obj = builder.sign(priv, hashes.SHA256())

    cert.parent.mkdir(parents=True, exist_ok=True)
    key.write_bytes(priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    cert.write_bytes(cert_obj.public_bytes(serialization.Encoding.PEM))
    print("[cert] Python 签发完成 SAN=IP:%s,DNS:localhost" % ip, flush=True)
    return True


def ensure_cert(cert: Path, key: Path, ip: str, force: bool = False) -> None:
    if cert.is_file() and key.is_file() and not force:
        try:
            from cryptography import x509
            c = x509.load_pem_x509_certificate(cert.read_bytes())
            san = c.extensions.get_extension_for_class(
                x509.SubjectAlternativeName).value
            ips = [str(i) for i in san.get_values_for_type(x509.IPAddress)]
            if ip in ips:
                print("[cert] 复用 %s (SAN 含 %s)" % (cert.name, ip), flush=True)
                return
            print("[cert] 现有证书 SAN=%s 不含 %s, 重新生成" % (ips, ip), flush=True)
        except Exception as exc:
            print("[cert] 复用现有证书 (校验跳过: %s)" % exc, flush=True)
            return

    if _gen_cert_python(cert, key, ip):
        return

    print("[cert] 回退到 openssl 命令行", flush=True)
    cert.parent.mkdir(parents=True, exist_ok=True)
    cmd = (
        f'openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 3650 '
        f'-keyout "{key}" -out "{cert}" -subj "/CN={ip}" '
        f'-addext "subjectAltName=IP:{ip},DNS:localhost" '
        f'-addext "basicConstraints=CA:FALSE"'
    )
    if os.system(cmd) != 0 or not cert.is_file():
        print("[cert] 两种方式都失败, 无法签发证书", file=sys.stderr)
        sys.exit(1)


# ---------------------------------------------------------------- 主入口

async def _serve(args) -> None:
    app = create_app(args.tcp_target)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()

    if args.no_tls:
        scheme = "http"
        ctx = None
    else:
        cert, key = Path(args.cert), Path(args.key)
        ensure_cert(cert, key, args.cert_ip or local_ip(), force=args.force_cert)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        scheme = "https"

    site = web.TCPSite(runner, args.host, args.port, ssl_context=ctx)
    await site.start()

    ip = args.cert_ip or local_ip()
    base = "%s://%s:%d" % (scheme, ip, args.port)
    print("[serve] %s://%s:%d" % (scheme, args.host, args.port), flush=True)
    print("[serve] 控制目标 -> tcp %s" % args.tcp_target, flush=True)
    print("[serve] VR 头显:    %s/xr" % base, flush=True)
    print("[serve] PC 控制台:  %s/console" % base, flush=True)

    try:
        await asyncio.Event().wait()          # 一直跑
    finally:
        await runner.cleanup()


def main() -> int:
    p = argparse.ArgumentParser(description="WebXR -> 机器人 TCP 适配服务")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8443)
    p.add_argument("--tcp-target", default="192.168.40.10:9200",
                   help="机器人桥接的 TCP 端口")
    p.add_argument("--cert", default=str(ROOT / "certs" / "server.crt"))
    p.add_argument("--key", default=str(ROOT / "certs" / "server.key"))
    p.add_argument("--cert-ip", default="", help="写进证书 SAN 的 PC IP, 空=自动探测")
    p.add_argument("--force-cert", action="store_true")
    p.add_argument("--no-tls", action="store_true", help="调试用; WebXR 在 http 下不可用")
    args = p.parse_args()

    try:
        asyncio.run(_serve(args))
    except KeyboardInterrupt:
        print("\n[serve] stopped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
