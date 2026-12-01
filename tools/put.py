#!/usr/bin/env python3
"""用 SFTP 上传本地文件到机器人 (比 base64 干净, 不乱码)。

用法（单文件；整个目录请用 scp -r）:
    python put.py robot/bridge/config.py /home/xr/quest_webxr/robot/bridge/config.py
    python put.py --host 192.168.40.10 a.py /home/xr/a.py
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys

try:
    import paramiko  # noqa: E402
except ImportError:
    # 同 ssh_run.py: pylibs 里的 cryptography 版本不匹配时才回退到它
    sys.path.insert(0, r"E:\project\pylibs")
    import paramiko  # noqa: E402


def md5_local(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("local")
    p.add_argument("remote")
    p.add_argument("--host", default="192.168.40.10")
    p.add_argument("--user", default="xr")
    p.add_argument("--password", default="123")
    args = p.parse_args()

    if not os.path.isfile(args.local):
        print("本地文件不存在: %s" % args.local, file=sys.stderr)
        return 2

    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        cli.connect(args.host, 22, username=args.user, password=args.password,
                    timeout=10, banner_timeout=15, auth_timeout=15,
                    look_for_keys=False, allow_agent=False)
    except Exception as exc:
        print("SSH 失败: %s" % exc, file=sys.stderr)
        return 2

    sftp = cli.open_sftp()
    sftp.put(args.local, args.remote)
    # 复核
    stdin, stdout, _ = cli.exec_command("md5sum %s" % args.remote)
    remote_hash = stdout.read().decode().split()[0]
    stdin, stdout, _ = cli.exec_command(
        "python3 -m py_compile %s && echo OK" % args.remote)
    compile_ok = stdout.read().decode().strip() == "OK"
    sftp.close()
    cli.close()

    local_hash = md5_local(args.local)
    ok = local_hash == remote_hash
    print("%s -> %s@%s:%s  md5=%s  %s  compile=%s"
          % (args.local, args.user, args.host, args.remote, local_hash[:12],
             "MATCH" if ok else "MISMATCH(%s)" % remote_hash[:12],
             "OK" if compile_ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
