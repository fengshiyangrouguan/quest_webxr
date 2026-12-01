"""官方 /recorder 录包服务客户端 (通过机器人 rosbridge :9090)。

/recorder 是机器人上常驻的数据采集节点, 订阅了全部关节/末端/夹爪/相机/音频话题:
  /bag_recorder/recorder_act  (protocol/srv/RecorderAct)
      act: START_RECORD=1 / STOP_RECORD=3 / DELETE_BAG=4 ...
      bag_name, task_type=0 (DATA_COLLECTION), bag_process_mode=1 (LOCAL_ONLY)
  /bag_recorder/recorder_bag_delete
录完落在机器人 /home/xr/bagfiles/bags_local/<name>.tar (+ .json),
tar 里是 <name>/metadata.yaml + <name>_0.mcap.zstd。

这个模块只做线程里的同步调用; relay 里用 asyncio.to_thread 包起来。
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import rosapi_query as R  # noqa: E402

ACT_START = 1
ACT_STOP = 3
DELETE_BAG = 1

REMOTE_LOCAL = "/home/xr/bagfiles/bags_local"


def safe_name(project: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", project or "demo").strip("_") or "demo"
    return s[:40]


class OfficialBag:
    def __init__(self, host: str, user: str = "xr", password: str = "123",
                 ws_port: int = 9090, ssh_port: int = 22):
        self.host = host
        self.user = user
        self.password = password
        self.ws_port = ws_port
        self.ssh_port = ssh_port
        self.name = ""
        self.on = False
        self.t0 = 0.0

    # ---------- recorder_act ----------
    def _act(self, act: int, name: str) -> dict:
        c = R.Client(self.host, self.ws_port)
        try:
            req = {
                "act": act,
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
            return c.call("/bag_recorder/recorder_act", req, wait=20) or {}
        finally:
            c.close()

    def start(self, project: str) -> dict:
        name = "%s_%s" % (safe_name(project), time.strftime("%Y%m%d-%H%M%S"))
        r = self._act(ACT_START, name)
        if not r.get("res"):
            raise RuntimeError("recorder 拒绝开始: %s" % (r.get("error_msg") or r))
        self.name = name
        self.on = True
        self.t0 = time.time()
        return {"name": name, "failed": r.get("record_failed_topics") or []}

    def stop(self) -> dict:
        if not self.on:
            return {}
        name = self.name
        r = self._act(ACT_STOP, name)
        self.on = False
        return {"name": name, "duration": round(time.time() - self.t0, 2),
                "res": bool(r.get("res")), "error": r.get("error_msg") or ""}

    def delete(self, name: str) -> dict:
        if not name:
            return {}
        res = {}
        try:
            c = R.Client(self.host, self.ws_port)
            try:
                res = c.call("/bag_recorder/recorder_bag_delete",
                             {"act": DELETE_BAG, "bag_names": [name]},
                             wait=20) or {}
            finally:
                c.close()
        except Exception as exc:
            res = {"error": str(exc)}
        removed = []
        try:
            import paramiko
            cli = paramiko.SSHClient()
            cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            cli.connect(self.host, self.ssh_port, username=self.user,
                        password=self.password, timeout=10, banner_timeout=15,
                        auth_timeout=15, look_for_keys=False, allow_agent=False)
            sftp = cli.open_sftp()
            for base in ("bags_local", "bags"):
                for ext in (".tar", ".json"):
                    p = "/home/xr/bagfiles/%s/%s%s" % (base, name, ext)
                    try:
                        sftp.remove(p)
                        removed.append(p)
                    except Exception:
                        pass
            cli.close()
        except Exception:
            pass
        return {"ok": True, "service": res, "removed": removed}

    # ---------- 等 recorder 写完 / 下载到 PC ----------
    def _sftp(self):
        import paramiko
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        cli.connect(self.host, self.ssh_port, username=self.user,
                    password=self.password, timeout=10, banner_timeout=15,
                    auth_timeout=15, look_for_keys=False, allow_agent=False)
        return cli, cli.open_sftp()

    def _wait_ready(self, sftp, name: str, timeout: float) -> dict:
        remote_tar = "%s/%s.tar" % (REMOTE_LOCAL, name)
        remote_json = "%s/%s.json" % (REMOTE_LOCAL, name)
        deadline = time.time() + timeout
        size = 0
        want = 0
        while time.time() < deadline:
            try:
                size = sftp.stat(remote_tar).st_size
                with sftp.open(remote_json, "r") as fh:
                    meta = json.loads(fh.read())
                want = int(meta.get("file_size") or 0)
                # tar 可能还在写: 大小达到 json 里的 file_size 且稳定 0.3s 才算完
                if size > 0 and (want <= 0 or size >= want):
                    time.sleep(0.3)
                    if sftp.stat(remote_tar).st_size == size:
                        return {"ok": True, "size": size, "want": want,
                                "tar": remote_tar, "json": remote_json}
            except Exception:
                pass
            time.sleep(0.5)
        return {"ok": False, "size": size, "want": want,
                "tar": remote_tar, "json": remote_json,
                "error": "等不到完整 %s" % remote_tar}

    def wait_ready(self, name: str, timeout: float = 60.0) -> dict:
        """只等 recorder 把 tar/json 写完, 不下载。"""
        if not name:
            return {"ok": False, "error": "empty name"}
        try:
            cli, sftp = self._sftp()
        except Exception as exc:
            return {"ok": False, "error": "SSH 失败: %s" % exc}
        try:
            return self._wait_ready(sftp, name, timeout)
        finally:
            try:
                cli.close()
            except Exception:
                pass

    def download(self, name: str, dest_dir: Path, timeout: float = 60.0) -> dict:
        """等 recorder 写完, 把 tar/json 拷到 dest_dir。返回本地路径。"""
        if not name:
            return {"ok": False, "error": "empty name"}
        try:
            cli, sftp = self._sftp()
        except Exception as exc:
            return {"ok": False, "error": "SSH 失败: %s" % exc}
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        try:
            r = self._wait_ready(sftp, name, timeout)
            if not r.get("ok"):
                return r
            local_tar = dest_dir / "episode.tar"
            local_json = dest_dir / "episode.json"
            sftp.get(r["tar"], str(local_tar))
            try:
                sftp.get(r["json"], str(local_json))
            except Exception:
                pass
            got = local_tar.stat().st_size
            return {"ok": True, "tar": str(local_tar), "json": str(local_json),
                    "size": got, "want": r.get("want", 0),
                    "remote": r["tar"],
                    "complete": (r.get("want", 0) <= 0 or got >= r["want"])}
        except Exception as exc:
            return {"ok": False, "error": "SFTP 下载失败: %s" % exc}
        finally:
            try:
                cli.close()
            except Exception:
                pass
