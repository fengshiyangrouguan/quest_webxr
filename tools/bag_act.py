#!/usr/bin/env python3
"""调用机器人官方 /recorder 的录包服务 (只动 recorder, 不动机械臂)。

用法 (PC 上, 通过 rosbridge :9090):
    python bag_act.py inventory
    python bag_act.py start --name quest_test --seconds 5
    python bag_act.py stop --name quest_test
"""
from __future__ import annotations

import argparse
import sys
import time

import rosapi_query as R

SVC = "/bag_recorder/recorder_act"


def act(c, act_id: int, name: str, extra=None):
    req = {
        "act": act_id,
        "bag_name": name,
        "task_type": 0,                 # TASK_TYPE_DATA_COLLECTION
        "bag_process_mode": 1,          # BAG_PROCESS_MODE_LOCAL_ONLY
        "action_timestamp": int(time.time() * 1e9),
        "collection_id": "",
        "task_id": "",
        "data_id": "",
        "event_id": 0,
        "topic_name": "",
        "voice_source": 0,
        "voice_record_request": 0,
        "voice_file": "",
    }
    if extra:
        req.update(extra)
    return c.call(SVC, req, wait=20)


def inventory(c):
    return c.call("/bag_recorder/recorder_bag_inventory",
                  {"command": 1, "start_index": 0, "max_nums": 50}, wait=20)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["start", "stop", "pause", "resume", "cancel",
                                   "inventory"])
    p.add_argument("--name", default="quest_test_%d" % int(time.time()))
    p.add_argument("--seconds", type=float, default=0.0,
                   help="start 后自动 stop 的秒数, 0=不自动停")
    p.add_argument("--host", default="192.168.127.10")
    p.add_argument("--port", type=int, default=9090)
    args = p.parse_args()

    c = R.Client(args.host, args.port)
    try:
        if args.cmd == "inventory":
            print(inventory(c))
            return 0
        ids = {"start": 1, "stop": 3, "pause": 2, "resume": 7, "cancel": 9}
        print("act", args.cmd, "->", act(c, ids[args.cmd], args.name))
        if args.cmd == "start" and args.seconds > 0:
            time.sleep(args.seconds)
            print("auto stop ->", act(c, 3, args.name))
            time.sleep(1.0)
            print("inventory ->", inventory(c))
    finally:
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
