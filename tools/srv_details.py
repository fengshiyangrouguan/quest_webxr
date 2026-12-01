#!/usr/bin/env python3
"""读取 ROS2 服务的请求/响应字段定义 (只查询, 不调用服务)。

用法:
    python srv_details.py --host 192.168.31.179 --svc /databridge/enable_control ...
"""
from __future__ import annotations

import argparse
import sys

import rosapi_query as R

DEFAULT = [
    "/databridge/enable_control",
    "/databridge/enable_teleopt_device",
    "/databridge/switch_teleopt_device",
    "/application/switch_sdk_controller_mode",
    "/realtime_controller_manager/switch_controller_mode",
    "/switch_realtime_controller_mode",
    "/whole_body_controller/set_control_mode",
    "/vr/meta_quest_control/trigger",
]


def dump(c, srv_type: str, kind: str) -> None:
    """rosapi 的 *Details 请求字段是 type; 返回体直接就是 {typedefs:[...]}"""
    resp = c.call("/rosapi/service_" + kind + "_details", {"type": srv_type}, wait=8)
    print("  --- %s ---" % kind)
    if not resp:
        print("    (无响应)")
        return
    if isinstance(resp, dict) and resp.get("__error__"):
        print("    错误: %s" % resp["__error__"])
        return
    tds = (resp or {}).get("typedefs") if isinstance(resp, dict) else None
    if not tds:
        print("    (无字段定义) raw=%s" % str(resp)[:200])
        return
    for td in tds:
        names = td.get("fieldnames") or []
        ftypes = td.get("fieldtypes") or []
        lens = td.get("fieldarraylen") or []
        print("    [%s]" % td.get("type"))
        for i, (n, t) in enumerate(zip(names, ftypes)):
            ln = lens[i] if i < len(lens) else -1
            suffix = "" if ln == -1 else "  (array[%d])" % ln
            print("      %-28s %s%s" % (n, t, suffix))
        # 枚举常量对: constnames[i] <-> constvalues[i]
        cn = td.get("constnames") or []
        cv = td.get("constvalues") or []
        pairs = [(a, b) for a, b in zip(cn, cv)
                 if a not in ("SLOT_TYPES",) and isinstance(b, str)
                 and not b.startswith("(<")]
        if pairs:
            print("      -- 常量 --")
            for a, b in pairs:
                print("        %-32s = %s" % (a, b))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.31.179")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--svc", nargs="*", default=None)
    args = p.parse_args()

    services = args.svc or DEFAULT
    c = R.Client(args.host, args.port)
    for s in services:
        ty = (c.call("/rosapi/service_type", {"service": s}) or {}).get("type")
        print("\n=== %s" % s)
        print("  type: %s" % (ty or "(未知)"))
        if not ty:
            continue
        try:
            dump(c, ty, "request")
        except Exception as exc:
            print("  request 查询失败: %s" % exc)
        try:
            dump(c, ty, "response")
        except Exception as exc:
            print("  response 查询失败: %s" % exc)
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
