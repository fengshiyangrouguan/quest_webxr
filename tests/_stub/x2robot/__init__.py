"""x2robot SDK 的最小替身 —— 只用于在本机(Win)做 import / 装配测试, 不能连真机。"""
from . import geometry_msgs, sdk  # noqa: F401


def connect(addr):  # noqa: D401
    raise RuntimeError("stub: 本机没有真机 SDK")
