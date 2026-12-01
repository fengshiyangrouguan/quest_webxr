"""命令行入口: python -m robot.bridge.main --tcp 9200"""
from __future__ import annotations

import argparse
import sys
import threading
import time

from x2robot import connect

from . import config
from .core import Bridge
from .tcp_input import tcp_source


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="x2://127.0.0.1:50051")
    ap.add_argument("--tcp", type=int, default=0)
    ap.add_argument("--no-cam", action="store_true", help="关闭头部相机推流")
    ap.add_argument("--no-home", action="store_true")
    ap.add_argument("--status-hz", type=float, default=1.0)
    ap.add_argument("--maxdev", type=float, default=config.MAXDEV, help="左臂位移上限 m")
    ap.add_argument("--maxdev-r", type=float, default=config.MAXDEV_R,
                    help="右臂浮动框 m")
    ap.add_argument("--harddev", type=float, default=config.HARDDEV,
                    help="绝对包络 m (相对启动位置, 不可被重锚绕过)")
    ap.add_argument("--servo-hz", type=float, default=config.SERVO_HZ)
    ap.add_argument("--grip-rate", type=float, default=config.GRIP_RATE,
                    help="夹爪目标变化上限 (单位/秒, 默认 %.1f)" % config.GRIP_RATE)
    ap.add_argument("--run-sec", type=float, default=0.0,
                    help="总运行秒数, 0=不限制 (用于无人值守测试)")
    args = ap.parse_args()

    config.MAXDEV = args.maxdev
    config.MAXDEV_R = args.maxdev_r
    config.HARDDEV = args.harddev
    config.GRIP_RATE = args.grip_rate

    print("连接 %s" % args.host)
    robot = connect(args.host)
    bridge = Bridge(robot, no_home=args.no_home)
    bridge.run()

    if args.tcp:
        # 启动接收服务端，接收所有来自PC的JSON指令行并把执行状态回传给所有已连接客户端
        threading.Thread(target=tcp_source,
                         args=(bridge, args.tcp, not args.no_cam), daemon=True).start()

    period = 1.0 / max(args.status_hz, 0.1)
    try:
        while bridge.running and not bridge.abort_reason:
            if args.run_sec and time.time() - bridge.start_t > args.run_sec:
                print("\n  到达 --run-sec %.0fs, 正常退出" % args.run_sec)
                break
            time.sleep(period)
            print("  %6.1fs | %s" % (time.time() - bridge.start_t, bridge.status_line()))
    except KeyboardInterrupt:
        print("\n  Ctrl-C")
    finally:
        bridge.shutdown(home=not args.no_home)
    if bridge.abort_reason:
        print("\nRESULT: ABORTED (%s)" % bridge.abort_reason)
        return 1
    print("\nRESULT: OK  sent=%d servo=%.0fHz read=%.0fHz maxdev=%.1fmm"
          % (bridge.sent, bridge.servo_rate, bridge.read_rate, bridge.max_dev * 1000))
    return 0


if __name__ == "__main__":
    sys.exit(main())
