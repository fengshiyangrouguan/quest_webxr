#!/usr/bin/env python3
"""只读: 列出服务/节点, 可按关键字过滤。用于找恢复类服务。"""
from __future__ import annotations

import argparse
import json
import re
import sys

import rosapi_query as R


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.40.10")
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--what", choices=("services", "nodes", "types"), default="services")
    p.add_argument("--grep", default="")
    args = p.parse_args()

    c = R.Client(args.host, args.port)
    r = c.call("/rosapi/%s" % args.what, {}, wait=15)
    c.close()
    if not isinstance(r, dict):
        print("无响应: %s" % json.dumps(r, ensure_ascii=False)[:400])
        return 2
    items = r.get(args.what)
    if items is None:
        for k, v in r.items():
            if isinstance(v, list):
                items = v
                break
    items = items or []
    pat = re.compile(args.grep, re.I) if args.grep else None
    hits = [x for x in items if not pat or pat.search(str(x))]
    print("%d / %d 项" % (len(hits), len(items)))
    for x in sorted(hits):
        print("  " + str(x))
    return 0


if __name__ == "__main__":
    sys.exit(main())
