#!/usr/bin/env python3
"""用 CDP 打开 xr.html, 检查 JS 异常, 并用桌面预览模拟按键验证指令链路。

Quest 上跑不了的东西 (XR 位姿) 这里测不到, 但页面逻辑、WS 通道、
离合/归零/限速这些都能在 Chromium 里验证。

用法:
    python tools/xr_page_test.py --url https://192.168.40.8:8443/xr
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cdp_bench as C  # noqa: E402

try:                                   # 控制台是 GBK, 打印 ✔/✘ 会炸
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def find_browser(explicit: str) -> str:
    if explicit and os.path.isfile(explicit):
        return explicit
    for p in BROWSERS:
        if os.path.isfile(p):
            return p
    raise SystemExit("找不到 Chromium 浏览器")


class Cdp:
    def __init__(self, port: int):
        target = None
        deadline = time.time() + 25
        while time.time() < deadline and not target:
            try:
                for t in C.http_json("http://127.0.0.1:%d/json" % port):
                    if t.get("type") == "page":
                        target = t
                        break
            except Exception:
                pass
            if not target:
                time.sleep(0.4)
        if not target:
            raise SystemExit("CDP 没有可用的 page target")
        self.sock, rest = C.ws_connect(target["webSocketDebuggerUrl"])
        self.reader = C.Reader(self.sock, rest)
        self.next_id = 1
        self.events = []

    def _pump(self, timeout: float):
        end = time.time() + timeout
        while time.time() < end:
            f = self.reader.frame()
            if not f:
                return False
            op, payload = f
            if op != 1:
                continue
            m = json.loads(payload)
            if "id" in m:
                self._pending[m["id"]] = m
            else:
                self.events.append(m)
            return True
        return False

    def start(self):
        self._pending = {}

    def call(self, method, params=None, timeout=15.0):
        mid = self.next_id
        self.next_id += 1
        C.send_text(self.sock, json.dumps({"id": mid, "method": method,
                                           "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            if mid in self._pending:
                return self._pending.pop(mid)
            try:
                f = self.reader.frame()
            except Exception:
                break
            if not f:
                break
            op, payload = f
            if op != 1:
                continue
            m = json.loads(payload)
            if "id" in m:
                self._pending[m["id"]] = m
            else:
                self.events.append(m)
        return {}

    def eval(self, expr, timeout=15.0):
        r = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True,
        }, timeout=timeout)
        res = r.get("result", {}).get("result", {})
        if "value" in res:
            return res["value"]
        exc = r.get("result", {}).get("exceptionDetails")
        return {"__error__": str(exc)[:400]} if exc else None

    def key(self, code, kind="keyDown", vk=0):
        self.call("Input.dispatchKeyEvent", {
            "type": kind, "code": code, "key": "x", "windowsVirtualKeyCode": vk,
        })

    def drain_errors(self):
        out = []
        for e in self.events:
            meth = e.get("method")
            p = e.get("params", {})
            if meth == "Runtime.exceptionThrown":
                d = p.get("exceptionDetails", {})
                out.append("EXCEPTION: " + (d.get("text") or "") + " " +
                           str(d.get("exception", {}).get("description", ""))[:300])
            elif meth == "Log.entryAdded":
                en = p.get("entry", {})
                if en.get("level") in ("error", "warning"):
                    txt = str(en.get("text"))
                    # 自签证书的告警是预期的, 不算页面问题
                    if "SSL certificate" in txt or "certificate" in txt.lower():
                        continue
                    out.append("LOG[%s]: %s" % (en.get("level"), txt[:300]))
            elif meth == "Runtime.consoleAPICalled":
                if p.get("type") in ("error", "warning"):
                    out.append("CONSOLE: " + " ".join(
                        str(a.get("value")) for a in p.get("args", []))[:300])
        self.events = []
        return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://192.168.40.8:8443/xr")
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--browser", default="")
    ap.add_argument("--wait", type=float, default=4.0)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--headless", action="store_true", default=True)
    args = ap.parse_args()

    exe = find_browser(args.browser)

    # 安全闸门: 这个测试会 "抓取 + 移动 + 松开", 如果 relay 指向真机,
    # 它就会真的驱动机械臂。必须确认目标是本地虚拟桥接。
    try:
        import urllib.request
        import ssl as _ssl
        ctx = _ssl._create_unverified_context()
        base = args.url.rsplit("/", 1)[0]
        with urllib.request.urlopen(base + "/stats", context=ctx, timeout=5) as r:
            st = json.loads(r.read().decode())
        target = str(st.get("tcp_target", ""))
        print("[+] relay tcp_target = %s" % target)
        if not (target.startswith("127.0.0.1") or target.startswith("localhost")):
            print("\n[!] 拒绝运行: relay 指向 %s, 这是真机!" % target, file=sys.stderr)
            print("    本测试会产生 grab/delta/release 指令, 会真的移动机械臂。",
                  file=sys.stderr)
            print("    请先让 relay 指向本地虚拟桥接: "
                  "python relay/serve.py --port 8080 --tcp-target 127.0.0.1:9200",
                  file=sys.stderr)
            return 3
    except SystemExit:
        raise
    except Exception as exc:
        print("[!] 无法确认 relay 目标 (%s), 为安全起见拒绝运行" % exc, file=sys.stderr)
        return 3

    profile = tempfile.mkdtemp(prefix="xrpage-")
    cmd = [exe,
           "--headless=new", "--remote-debugging-port=%d" % args.port,
           "--ignore-certificate-errors", "--allow-insecure-localhost",
           "--enable-unsafe-swiftshader", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--disable-gpu-sandbox",
           "--user-data-dir=" + profile, "about:blank"]
    print("[+] 启动 %s" % os.path.basename(exe))
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cdp = None
    try:
        cdp = Cdp(args.port)
        cdp.start()
        for m in ("Page.enable", "Runtime.enable", "Log.enable"):
            cdp.call(m)
        cdp.call("Page.navigate", {"url": args.url})
        time.sleep(args.wait)

        errs = cdp.drain_errors()
        print("\n[1] 页面加载")
        print("    secure ctx :", cdp.eval("String(window.isSecureContext)"))
        print("    navigator.xr:", cdp.eval("String(!!navigator.xr)"))
        print("    XR 状态    :", cdp.eval("document.getElementById('s-xr').textContent"))
        print("    WS 状态    :", cdp.eval("document.getElementById('s-ws').textContent"))
        print("    通道 S.wsOk:", cdp.eval("S.wsOk"))
        print("    JS 异常    :", errs if errs else "无")

        print("\n[2] 等待机器人状态")
        time.sleep(1.5)
        bot = cdp.eval("S.bot")
        print("    bot status :", json.dumps(bot, ensure_ascii=False) if bot else None)
        print("    HUD 伺服   :", cdp.eval("document.getElementById('s-servo').textContent"))
        print("    HUD 机器人 :", cdp.eval("document.getElementById('s-bot').textContent"))

        print("\n[3] 桌面预览: 前进 1.2s (位置模式: 应产生位移增量)")
        cdp.eval("document.getElementById('flat').click()")
        time.sleep(0.4)
        cdp.key("KeyW", "keyDown", 87)
        time.sleep(1.2)
        cdp.key("KeyW", "keyUp", 87)
        time.sleep(0.2)
        dp1 = cdp.eval("S.dpOut.left")
        print("    按住 W 1.2s -> dpOut.left =", dp1, " 离合:", cdp.eval("S.clutch.left.on"))

        print("\n[4] 反向: 后退 1.2s (位移应减小)")
        cdp.key("KeyS", "keyDown", 83)
        time.sleep(1.2)
        cdp.key("KeyS", "keyUp", 83)
        time.sleep(0.2)
        dp2 = cdp.eval("S.dpOut.left")
        print("    按住 S 1.2s -> dpOut.left =", dp2)
        sent = cdp.eval("S.sent")
        print("    已发送帧数 :", sent)

        print("\n[5] 停止桌面预览 (应发 release, 不是归零)")
        cdp.eval("document.getElementById('flat').click()")
        time.sleep(0.5)
        print("    停止后 离合 L =", cdp.eval("S.clutch.left.on"))
        print("    停止后 dpOut.left =", cdp.eval("S.dpOut.left"))

        errs2 = cdp.drain_errors()
        print("\n[6] 全程 JS 异常:", errs2 if errs2 else "无")

        ok = (cdp.eval("S.wsOk") is True
              and isinstance(bot, dict) and bot.get("servo_hz", 0) > 100
              and isinstance(dp1, list) and abs(dp1[0]) > 0.15
              and isinstance(dp2, list) and abs(dp2[0]) < abs(dp1[0])
              and cdp.eval("S.clutch.left.on") is False
              and not errs and not errs2)
        print("\nRESULT: %s" % ("PASS" if ok else "CHECK ABOVE"))
        return 0 if ok else 1
    finally:
        if cdp and not args.keep:
            try:
                cdp.sock.close()
            except Exception:
                pass
        if not args.keep:
            proc.terminate()


if __name__ == "__main__":
    sys.exit(main())
