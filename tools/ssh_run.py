#!/usr/bin/env python3
"""在机器人上执行命令 (非交互 SSH)。

凭据来自官方文档: ssh xr@<robot>  密码 123

用法:
    python ssh_run.py --host 192.168.31.179 --cmd "whoami" --cmd "ros2 node list"
"""
from __future__ import annotations

import argparse
import sys

try:
    import paramiko  # noqa: E402
except ImportError:
    # E:\project\pylibs 里的 cryptography 是给另一个 Python 版本编的,
    # 在当前解释器上 import 会 DLL load failed, 所以优先用 site-packages。
    sys.path.insert(0, r"E:\project\pylibs")
    import paramiko  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.31.179")
    p.add_argument("--user", default="xr")
    p.add_argument("--password", default="123")
    p.add_argument("--cmd", action="append", default=[])
    p.add_argument("--script", default="", help="本地 .sh 文件, 远程用 bash -s 执行")
    p.add_argument("--timeout", type=float, default=25.0)
    args = p.parse_args()
    if not args.cmd and not args.script:
        p.error("需要 --cmd 或 --script")

    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        cli.connect(args.host, port=22, username=args.user,
                    password=args.password, timeout=10, banner_timeout=15,
                    auth_timeout=15, look_for_keys=False, allow_agent=False)
    except Exception as exc:
        print("SSH 连接失败: %s" % exc, file=sys.stderr)
        return 2

    print("[+] ssh %s@%s 已连接" % (args.user, args.host))

    if args.script:
        with open(args.script, "r", encoding="utf-8") as fh:
            body = fh.read()
        print("\n$ <script %s>" % args.script)
        stdin, stdout, stderr = cli.exec_command("bash -s", timeout=args.timeout)
        stdin.write(body)
        stdin.channel.shutdown_write()
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        rc = stdout.channel.recv_exit_status()
        if out.strip():
            print(out.rstrip())
        if err.strip():
            print("[stderr] " + err.rstrip())
        if rc != 0:
            print("[exit %d]" % rc)
        cli.close()
        return 0

    for cmd in args.cmd:
        print("\n$ %s" % cmd)
        try:
            stdin, stdout, stderr = cli.exec_command(cmd, timeout=args.timeout)
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            rc = stdout.channel.recv_exit_status()
            if out.strip():
                print(out.rstrip())
            if err.strip():
                print("[stderr] " + err.rstrip())
            if rc != 0:
                print("[exit %d]" % rc)
        except Exception as exc:
            print("[error] %s" % exc)
    cli.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
