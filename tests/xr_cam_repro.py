#!/usr/bin/env python3
"""无头复现: xr.html 的头部相机面板到底有没有被画出来。

链路 (与真机完全相同, 只把机器人换成假的、把头显换成假 XR 设备):

    tests/xr_fake_xr.js  ->  假 WebXR 设备 (驱动真实 render())
    mock TCP :9299       ->  假机器人 (定时推 {"type":"frame","jpeg":...})
    serve.py  :8099      ->  真实 relay (TLS 关掉, 用 http)
    Edge headless + CDP  ->  真实页面 + 真实 WebGL (SwiftShader)

输出: 一张 PNG (gl.readPixels 原样读回的画面) + 统计。
用法:
    python tests/xr_cam_repro.py --out tests/_cam_shot.png
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "tools"))

import cdp_bench as C  # noqa: E402  (复用已有的极简 CDP 客户端)

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


# ---------------------------------------------------------------- 测试图
def make_test_jpeg(path: Path) -> None:
    """四象限高对比图: 用来一眼判断"看到的是相机画面还是黑"以及上下是否翻转。"""
    from PIL import Image, ImageDraw

    w, h = 640, 360
    im = Image.new("RGB", (w, h), (0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, w // 2 - 1, h // 2 - 1], fill=(220, 30, 30))        # 左上 红
    d.rectangle([w // 2, 0, w - 1, h // 2 - 1], fill=(30, 200, 60))        # 右上 绿
    d.rectangle([0, h // 2, w // 2 - 1, h - 1], fill=(40, 90, 230))        # 左下 蓝
    d.rectangle([w // 2, h // 2, w - 1, h - 1], fill=(240, 210, 40))       # 右下 黄
    d.rectangle([0, 0, w - 1, h - 1], outline=(255, 255, 255), width=14)   # 白边
    d.rectangle([w // 2 - 3, 0, w // 2 + 2, h - 1], fill=(255, 255, 255))  # 中竖线
    im.save(path, "JPEG", quality=85)


# ---------------------------------------------------------------- 假机器人
class FakeRobot(threading.Thread):
    """serve.py 连上来以后, 按 8Hz 推 JPEG 帧 (与 servo_bridge cam_loop 同频)。"""

    def __init__(self, port: int, jpeg_b64: str) -> None:
        super().__init__(daemon=True)
        self.port = port
        self.jpeg = jpeg_b64
        self.running = True
        self.conns: list[socket.socket] = []
        self.lock = threading.Lock()
        self.types: dict = {}
        self.sent = 0

    def run(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", self.port))
        srv.listen(4)
        srv.settimeout(0.3)
        threading.Thread(target=self._pump, daemon=True).start()
        while self.running:
            try:
                c, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            c.settimeout(0.3)
            with self.lock:
                self.conns.append(c)
            threading.Thread(target=self._drain, args=(c,), daemon=True).start()
        srv.close()

    def _drain(self, c: socket.socket) -> None:
        buf = b""
        while self.running:
            try:
                chunk = c.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    m = json.loads(line)
                except Exception:
                    continue
                t = m.get("type", "?")
                with self.lock:
                    self.types[t] = self.types.get(t, 0) + 1
        with self.lock:
            if c in self.conns:
                self.conns.remove(c)

    def _pump(self) -> None:
        frames = [
            json.dumps({"type": "frame", "cam": "left", "jpeg": self.jpeg}) + "\n",
            json.dumps({"type": "frame", "cam": "head", "jpeg": self.jpeg}) + "\n",
            json.dumps({"type": "frame", "cam": "right", "jpeg": self.jpeg}) + "\n",
        ]
        status = json.dumps({"type": "status", "servo_hz": 500, "stale": False,
                             "mode": "pos", "dp_mm": {"left": 12.3, "right": 0},
                             "aim": {"left": [237.4, -12.3, 88.0],
                                     "right": [-198.2, 305.6, -42.1]},
                             "grabbed": {"left": False, "right": False},
                             "aux": {"grip": {"left": 0.42, "right": 1.18},
                                     "head": [0.12, 0.35], "lift": 0.51,
                                     "chassis": [0, 0], "resetting": False,
                                     "grip_max": 1.5, "lift_max": 0.78},
                             "aux_actual": {"grip": {"left": 0.4, "right": 1.2},
                                            "lift": 0.51}}) + "\n"
        tick = 0
        while self.running:
            with self.lock:
                peers = list(self.conns)
            # 相机帧 8fps 太密, 无头软渲染会卡; 0.5s 一帧足够做 HUD 预览
            payloads = [status] + (frames if tick % 4 == 0 else [])
            tick += 1
            for c in peers:
                for payload in payloads:
                    try:
                        c.sendall(payload.encode())
                        self.sent += 1
                    except OSError:
                        with self.lock:
                            if c in self.conns:
                                self.conns.remove(c)
            time.sleep(0.125)


# ---------------------------------------------------------------- 主流程
def free_port(start: int) -> int:
    for p in range(start, start + 40):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("no free port")


def cdp_call(sock, reader, method, params=None, sid=None):
    sid = sid or cdp_call.n
    cdp_call.n += 1
    C.send_text(sock, json.dumps({"id": sid, "method": method, "params": params or {}}))
    while True:
        f = reader.frame()
        if not f:
            raise RuntimeError("CDP 断开")
        op, payload = f
        if op != 0x1:
            continue
        m = json.loads(payload)
        if m.get("id") == sid:
            return m


cdp_call.n = 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "_cam_shot.png"))
    ap.add_argument("--path", default="/xr", help="要打开的页面路由")
    ap.add_argument("--settle", type=float, default=5.0, help="进 VR 后等多久再抓帧")
    ap.add_argument("--grip", action="store_true",
                    help="给一只按着握持的假手柄 (看 HUD 的锁定状态)")
    ap.add_argument("--trig", action="store_true",
                    help="假手柄同时把扳机扣到底 (=1.0), 用于验证夹爪门控")
    ap.add_argument("--takeover", action="store_true",
                    help="先长按 X 接管再测 (否则离合被模式门控, 不会发 grab/delta)")
    ap.add_argument("--hud-out", default="",
                    help="把 HUD 画布导出成 PNG (叠加到测试相机画面上)")
    args = ap.parse_args()

    shot_png = Path(args.out)
    img_path = HERE / "_cam_test.jpg"
    make_test_jpeg(img_path)
    jpeg_b64 = base64.b64encode(img_path.read_bytes()).decode()

    http_port = free_port(8099)
    tcp_port = free_port(9299)
    cdp_port = free_port(9333)
    profile = Path(tempfile.mkdtemp(prefix="xrrepro-"))

    logf = open(HERE / "_repro_serve.log", "w", encoding="utf-8")
    procs: list[subprocess.Popen] = []

    def cleanup() -> None:
        for p in reversed(procs):
            try:
                p.terminate()
            except Exception:
                pass
        for p in procs:
            try:
                p.wait(timeout=5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        shutil.rmtree(profile, ignore_errors=True)

    try:
        robot = FakeRobot(tcp_port, jpeg_b64)
        robot.start()

        serve = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "relay" / "serve.py"), "--no-tls",
             "--port", str(http_port), "--tcp-target", "127.0.0.1:%d" % tcp_port],
            cwd=str(ROOT), stdout=logf, stderr=subprocess.STDOUT)
        procs.append(serve)

        edge = subprocess.Popen([
            EDGE, "--headless=new",
            "--remote-debugging-port=%d" % cdp_port,
            "--user-data-dir=%s" % profile,
            "--no-first-run", "--no-default-browser-check", "--disable-extensions",
            "--enable-unsafe-swiftshader", "--use-angle=swiftshader",
            "--window-size=1024,1024", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(edge)

        target = None
        deadline = time.time() + 30
        while time.time() < deadline and target is None:
            try:
                for t in C.http_json("http://127.0.0.1:%d/json/list" % cdp_port):
                    if t.get("type") == "page":
                        target = t
                        break
            except Exception:
                pass
            time.sleep(0.4)
        if not target:
            print("[x] CDP 起不来", file=sys.stderr)
            return 2

        sock, rest = C.ws_connect(target["webSocketDebuggerUrl"])
        sock.settimeout(30)
        reader = C.Reader(sock, rest)

        cdp_call(sock, reader, "Page.enable")
        cdp_call(sock, reader, "Runtime.enable")
        fake_js = (HERE / "xr_fake_xr.js").read_text(encoding="utf-8")
        cdp_call(sock, reader, "Page.addScriptToEvaluateOnNewDocument",
                 {"source": fake_js})
        cdp_call(sock, reader, "Page.navigate",
                 {"url": "http://127.0.0.1:%d%s" % (http_port, args.path)})
        time.sleep(3.0)

        # 确认假设备生效 + 点 Enter
        r = cdp_call(sock, reader, "Runtime.evaluate", {
            "expression": "JSON.stringify({xr: !!navigator.xr, sec: window.isSecureContext,"
                          " btn: !!document.getElementById('enter')})",
            "returnByValue": True})
        print("[env]", r.get("result", {}).get("result", {}).get("value"))

        if args.grip or args.takeover:
            cdp_call(sock, reader, "Runtime.evaluate", {"expression": "window.__xrGrip = true"})
        if args.trig:
            cdp_call(sock, reader, "Runtime.evaluate", {"expression": "window.__xrTrig = true"})

        cdp_call(sock, reader, "Runtime.evaluate", {
            "expression": "document.getElementById('enter').click()"})
        time.sleep(1.0)                       # 等 enterVR 完成
        if args.takeover:
            # 长按 X > HOLD(1.0s) -> 接管 (zero -> safe), 之后离合才生效
            cdp_call(sock, reader, "Runtime.evaluate", {"expression": "window.__xrX = true"})
            time.sleep(1.3)
            cdp_call(sock, reader, "Runtime.evaluate", {"expression": "window.__xrX = false"})
            time.sleep(0.4)
        time.sleep(args.settle)
        r = cdp_call(sock, reader, "Runtime.evaluate", {
            "expression": "(document.getElementById('log')||{}).textContent || '(no log)'",
            "returnByValue": True})
        print("[log]", (r.get("result", {}).get("result", {}).get("value") or "")[:800])

        r = cdp_call(sock, reader, "Runtime.evaluate", {
            "expression": "JSON.stringify(window.__xrStats())", "returnByValue": True})
        print("[xr ]", r.get("result", {}).get("result", {}).get("value"))

        if not args.hud_out:
            cdp_call(sock, reader, "Runtime.evaluate", {"expression": "window.__xrWant = true"})
            time.sleep(0.5)
            r = cdp_call(sock, reader, "Runtime.evaluate", {
                "expression": "window.__xrShot || ''", "returnByValue": True})
            data_url = r.get("result", {}).get("result", {}).get("value") or ""
            if not data_url.startswith("data:image/png;base64,"):
                print("[x] 没抓到帧: %s" % json.dumps(r)[:300], file=sys.stderr)
                return 1
            shot_png.write_bytes(base64.b64decode(data_url.split(",", 1)[1]))
            print("[png]", shot_png, shot_png.stat().st_size, "bytes")

        # 导出 HUD 画布 (透明), 再叠到测试相机画面上, 得到"头显里看到的样子"
        if args.hud_out:
            r = cdp_call(sock, reader, "Runtime.evaluate", {
                "expression": "S.hudCanvas.toDataURL('image/png')",
                "returnByValue": True})
            hud_url = r.get("result", {}).get("result", {}).get("value") or ""
            if hud_url.startswith("data:image/png;base64,"):
                out = Path(args.hud_out)
                out.write_bytes(base64.b64decode(hud_url.split(",", 1)[1]))
                try:
                    from PIL import Image
                    hud = Image.open(out).convert("RGBA")
                    bg = Image.open(img_path).convert("RGB").resize(
                        hud.size, Image.BILINEAR).convert("RGBA")
                    Image.alpha_composite(bg, hud).convert("RGB").save(out)
                except Exception as exc:
                    print("[hud] 合成失败:", exc)
                print("[hud]", out, out.stat().st_size, "bytes")
            else:
                print("[x] 没拿到 HUD 画布", file=sys.stderr)

        try:
            st = C.http_json("http://127.0.0.1:%d/stats" % http_port)
            print("[relay]", json.dumps(st, ensure_ascii=False))
        except Exception:
            pass
        print("[mock] 已推 %d 条" % robot.sent)
        print("[mock] 页面发来的消息类型:", json.dumps(robot.types, ensure_ascii=False))
        sock.close()
        return 0
    finally:
        cleanup()
        logf.close()


if __name__ == "__main__":
    sys.exit(main())
