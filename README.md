# Quest WebXR 机器人遥操作

用 **Meta Quest 浏览器 + WebXR** 遥操作「量子 1 号 Pro（Quanta X1 Pro）」双臂机器人，
替代官方的 Pico 4 Ultra Enterprise 方案。

```
Quest 浏览器 (web/xr.html) ──HTTPS/WSS──► 你的电脑 (relay/serve.py) ──TCP :9200──► 机器人 (robot/bridge/) ──gRPC──► 双臂/夹爪/头/底盘
    WebXR 手柄/头显                    TLS + 静态页 + 转发               500Hz 伺服 + 安全机制            SDK 直连
         ▲ 相机画面 / 状态回传 ───────────────────────────────────────────────────────────────────────┘
```

> 为什么分三层：浏览器不能开裸 TCP（只能 WebSocket）；SDK 是 Linux 专用 wheel 且控制要 500Hz，
> 所以控制程序必须跑在机器人本机，PC 只做转接。

---

## 1. 新电脑环境配置（一次性）

### 1.1 软件

| 项 | 要求 |
|---|---|
| 系统 | Windows 10/11（本指南按 Windows 写；Linux/Mac 同理） |
| Python | 3.10+（安装时勾选 **Add Python to PATH**） |
| 浏览器 | Quest 自带浏览器（头显）；Chrome / Edge（PC 控制台） |
| SSH | Windows 10+ 自带 OpenSSH 客户端（`ssh` / `scp`） |

在项目根目录安装依赖：

```powershell
cd E:\project\XSquareRobot\quest_webxr
python -m pip install -r requirements.txt
```

`requirements.txt` 里三件东西各自负责：

- `aiohttp`：PC 中继（HTTPS + WebSocket + TCP 转发）；
- `cryptography`：中继**自动签发自签证书**（第一次运行、或 PC IP 变了时必需）；
- `paramiko`：`tools/put.py`、`tools/ssh_run.py`、数采 tar 的 SFTP 下载。

### 1.2 网络

```
头显 ──Wi-Fi──► PC ──网线──► 机器人
        (同一局域网)   (直连)
```

1. **PC 有线网卡**设为静态 IP，与机器人同网段：
   - IP `192.168.127.100`
   - 子网掩码 `255.255.255.0`
   - 网关留空

   > 机器人有线 IP 以现场为准：本项目当前是 `192.168.127.10`，旧环境可能是
   > `192.168.10.1`。下面所有命令里的 `192.168.127.10` 按实际地址替换。
2. **PC Wi-Fi** 连到头显所在的局域网（例如 `192.168.40.x`），记下 PC 的 Wi-Fi IP
   （中继启动时会自动探测并打印，见 §4）。
3. 验证（PowerShell）：

```powershell
ping 192.168.127.10
Test-NetConnection 192.168.127.10 -Port 22     # 机器人 SSH
```

4. **Windows 防火墙放行 TCP 8080（入站）**：首次运行 `python relay\serve.py` 时如果弹出
   “是否允许 Python 访问网络”，两个网络都勾选；或者手动在
   “Windows Defender 防火墙 → 高级设置 → 入站规则” 新建 TCP 8080。

### 1.3 机器人端（通常已装好，确认即可）

| 项 | 值 |
|---|---|
| SSH | `ssh xr@192.168.127.10`，密码 `123` |
| SDK | `/home/xr/x2sdk/lib112b`（x2robot **1.1.2**） |
| 项目目录 | `/home/xr/quest_webxr` |

```powershell
ssh xr@192.168.127.10 "ls /home/xr/x2sdk/lib112b | head; ls /home/xr/quest_webxr"
```

> 机器人 Wi-Fi 地址是 `192.168.40.10`（或 `.34`）。没有网线时把下面所有
> `--tcp-target 192.168.127.10:9200` 换成 `192.168.40.10:9200` 即可，但延迟会高一些。

---

## 2. 部署 / 更新机器人端代码

**只在第一次部署或代码更新时做**，日常启动跳到 §3。

```powershell
cd E:\project\XSquareRobot\quest_webxr
scp -r robot scripts xr@192.168.127.10:/home/xr/quest_webxr/
```

没有 `scp` 时（或想逐文件校验 md5），用仓库自带工具：

```powershell
python tools\put.py robot\bridge\config.py /home/xr/quest_webxr/robot/bridge/config.py --host 192.168.127.10
python tools\ssh_run.py --host 192.168.127.10 --cmd "ls /home/xr/quest_webxr"
```

---

## 3. 启动机器人桥接（每次机器人上电后）

PowerShell 里 SSH 进机器人：

```powershell
ssh xr@192.168.127.10
# 密码：123
```

然后在机器人上执行：

```bash
cd /home/xr/quest_webxr
pkill -f '^python3 -u -m robot\.bridge\.main' 2>/dev/null
setsid nohup env PYTHONPATH=/home/xr/x2sdk/lib112b \
    python3 -u -m robot.bridge.main --tcp 9200 --status-hz 1 >> bridge.log 2>&1 < /dev/null &
sleep 5; tail -30 bridge.log
```

也可以不离开 PowerShell，一条命令搞定：

```powershell
ssh xr@192.168.127.10 "cd /home/xr/quest_webxr && pkill -f '^python3 -u -m robot\.bridge\.main' 2>/dev/null; setsid nohup env PYTHONPATH=/home/xr/x2sdk/lib112b python3 -u -m robot.bridge.main --tcp 9200 --status-hz 1 >> bridge.log 2>&1 < /dev/null & echo bridge-started"
```

**启动成功的标志**（`bridge.log` 里应能看到）：

```
work_mode  SDK : True
manip_mode END : True
  [cam] 可用相机: left, head, right
  [cam] head 编码器: ...
[TCP] 监听 :9200  (JSON 行: grab/delta/...)
  5.2s | [STALE] servo= 49xHz  dp L=0 R=0 mm ... fail L=0 R=0
```

- `[STALE]` 表示当前没有控制输入（看门狗把手臂保持住），**页面接管后会消失**，属正常。
- 常用参数：`--no-cam` 关视频、`--no-home` 退出时不回位、`--grip-rate 0` 关夹爪限速。
- **停止桥接**：`pkill -f '^python3 -u -m robot\.bridge\.main'`（默认退出时把双臂回位 1.5s）。
- 桥接启动即把机器人切到 **SDK 模式 + END_POSE**，并把双臂保持在当前位置。
  想切回官方模式，只能用机器人官方 WebUI / AI-X（SDK 接口切不回去）。

---

## 4. 启动 PC 中继（每次）

在 **新开的 PowerShell** 里（保持这个终端不要关）：

```powershell
cd E:\project\XSquareRobot\quest_webxr
python relay\serve.py --port 8080 --tcp-target 192.168.127.10:9200
```

终端会直接打印**两个由本机 IP 生成的可访问网址**：

```
[serve] https://0.0.0.0:8080
[serve] 控制目标 -> tcp 192.168.127.10:9200
[serve] VR 头显:    https://192.168.40.36:8080/xr
[serve] PC 控制台:  https://192.168.40.36:8080/console
```

- `192.168.40.36` 是**自动探测**的本机 IP（路由到机器人那块网卡）。PC 有多网卡、
  探测结果不是头显能访问的那个 IP 时，手动指定并重签证书：

```powershell
python relay\serve.py --port 8080 --tcp-target 192.168.127.10:9200 --cert-ip 192.168.40.36 --force-cert
```

- 服务只监听 **TLS**，必须用 `https://`（`http://` 会握手失败）。
- 首次访问会提示证书不受信任 → “高级 → 继续前往”。
- 自检：`curl -k https://127.0.0.1:8080/stats`，应返回 `"tcp_connected": true`。
- **关掉这个终端 = 停止中继**；要后台跑可以用任务计划、`start` 或单独开一个窗口。

---

## 5. 进入 VR 控制界面（头显）

1. 戴上 Quest，打开浏览器。
2. 输入终端打印的 **VR 头显** 网址，例如 `https://192.168.40.36:8080/xr`。
3. 首次访问：接受自签证书（高级 → 继续前往）。
4. 点 **进入 VR**。
5. 进入后应看到：头部相机画面 + 左右小窗、HUD（航向带 / 地平线 / 双臂数据 / 升降台 / 底部状态）。
6. **长按 X 接管**（约 1 秒）→ 机械臂 zero→safe，头部左右回正；之后**按住握持**才跟手。

**USB 备选（不依赖 Wi-Fi）**：

```powershell
cd E:\project\XSquareRobot\quest_webxr
.\start_tunnel.ps1          # adb reverse，需要 USB 调试已授权
```

然后在头显里打开 `http://localhost:8080/xr`（中继仍然要先在 PC 上启动）。

> `start_tunnel.ps1` 里的 `$adb` 路径是作者机器上的
> `E:\project\tools\platform-tools\adb.exe`，换电脑时改成自己的 adb 路径。

**桌面预览（没有头显时）**：同一个网址，点“桌面预览”，用 WASD / R F 移动虚拟手，
走的是和 VR 完全相同的位置模式通道。

---

## 6. 进入 PC 后台界面（控制台）

浏览器打开终端打印的 **PC 控制台** 网址，例如 `https://192.168.40.36:8080/console`
（直接访问 `/` 会 302 到 `/console`）。

左侧工具栏切换 3 个工作区：

| 工作区 | 内容 |
|---|---|
| ① 状态 / 数采 | 双臂状态、设备连接、**回零位 / 安全位 / 急停**、进入数采、头部控制模式（头显 / 手柄）、三路实时画面、指令失败率与帧率 |
| ② 机器人控制 | **底盘 / 左臂 / 右臂 / 升降台 / 头部** 五个独立按钮切换；键盘控制见 §7.2 |
| ③ 数采设置 | 项目名、副本保存路径（可留空）、分辨率、码率、相机帧率；已录制列表 + 删除 |

- 头部控制模式会实时同步到头显：头显模式锁住摇杆，手柄模式锁住头显。
- 控制台的“急停”是软急停（`stop`）：双臂保持当前位置，不退出桥接进程。
- 控制台和头显**同时只能有一端控制机械臂**，建议同一时间只用一个。

---

## 7. 全部键位

### 7.1 VR 手柄

> 长按 = 按住约 **1.0s**；短按 = 小于 **0.35s**。
> **X** 在左手柄面板，**A / B** 在右手柄面板。

| 输入 | 功能 |
|---|---|
| **握持 Grip（按住）** | 离合：按住 = 机械臂跟手；松开 = 原地锁定（仅接管态有效） |
| **扳机 Trigger** | 夹爪 0~1.5；只在“锁定（松开握持）”时发指令，重新锁定后要先动一下扳机才接管；默认不扣 = 张开（方向反了改 `GRIP_INVERT`） |
| **左摇杆** | 底盘：上推前进 / 下推后退 / 左右转向（随时可用，死区 0.25） |
| **右摇杆 Y** | 升降台：上推升 / 下推降（0.12 m/s，随时可用） |
| **头显转动** | 头部云台（头显模式；弧度，左右限 ±1.12，俯仰 −0.06~0.90） |
| **左手 Y + 右摇杆** | 头部云台（手柄模式，由 PC 控制台切换） |
| **长按 X**（待机） | 接管：zero → safe，进入接管态；**头部左右回正** |
| **短按 X**（接管 / 暂停态） | 暂停 ↔ 恢复（暂停时离合无效） |
| **长按 X**（接管 / 暂停态） | 回零位（reset）+ 退出接管；头部保持可动，回零完成后左右回中 |
| **长按 A+B**（右手） | to_safe（回安全位形）；保持接管态、不碰头部；**需先松开握持**——离合按住时会忽略 |
| **长按 A**（右手面板上键） | 开始 / 结束录制（**停止有延迟，见 §8**） |
| **长按 B**（右手面板下键） | 丢弃本轮录制（同样要等停止流程） |

调试用 URL 参数：

- `?raw=1`：画面上显示手柄原始按钮/摇杆读数（排查按键索引）；
- `?yaw=<度>`：绕竖直轴旋转操作者朝向（站位和机器人不同向时用）。

### 7.2 PC 控制台键盘

先用左侧按钮选部位（**底盘 / 左臂 / 右臂 / 升降台 / 头部**），
点一下页面获得键盘焦点，**按住持续运动、松开即停**；按住 **Shift** = 慢速（0.35×）。

| 部位 | 按键 |
|---|---|
| 底盘 | `W` / `S` 前进 / 后退，`A` / `D` 左转 / 右转 |
| 升降台 | `W` / `S` 上升 / 下降 |
| 头部 | `W` / `S` 抬头 / 低头，`A` / `D` 左转 / 右转 |
| 左臂 / 右臂 | `W` / `S` 前后 X，`A` / `D` 左右 Y，`Q` / `E` 上下 Z，`R` / `F` 俯仰 Rx，`T` / `G` 偏航 Ry，`Y` / `H` 翻滚 Rz，`Z` 夹爪开，`X` 夹爪合 |

---

## 8. 录制（数采）与「停止延迟」⚠️

**开始**：头显长按 A，或控制台点「进入数采」。
relay 会做两件事：起机器人常驻 `/recorder` 的官方录包（MCAP tar），
同时把页面下发的控制指令写进 `commands.jsonl`。

**停止**：头显长按 A（或控制台点「停止数采」）。

> **停止不是瞬时的，必须等分片/文件写完。**
>
> relay 收到停止后：
> 1. 先给机器人发 `STOP_RECORD`；
> 2. 然后**等官方 recorder 把这一包的 tar 写完**——反复检查 tar 大小是否达到
>    json 里的 `file_size` 且 0.3s 内不再增长，**最长等 60s**；
> 3. 如果控制台里填了「副本保存路径」，还要 SFTP 把 `episode.tar` 拉到 PC（更久）；
> 4. 写 `meta.json`，广播“数采结束”。
>
> 在这期间：**头显 HUD 的 REC 不会立刻消失、控制台按钮仍显示“停止数采”**。
> 请耐心等到 REC 消失 / 控制台提示结束，**不要关桥接、拔网线、关 relay 终端**，
> 否则这一包可能不完整。

- **丢弃本轮（长按 B）**同样要先走一遍停止流程，然后才删包，也要等。
- 原始包在机器人：`/home/xr/bagfiles/bags_local/<项目>_<时间戳>.tar`
  （tar 内是 `metadata.yaml` + `*.mcap.zstd`）。
- PC 副本（填了副本路径才有）：`<副本路径>/<项目>/<时间戳>/`
  下有 `episode.tar`、`episode.json`、`commands.jsonl`、`meta.json`。
- 体积：**3 秒约 33MB**（原生相机/深度/点云都录）。长期采集要定期清理机器人磁盘。

---

## 9. 目录结构

```
quest_webxr/
├── web/
│   ├── console.html        # PC 控制台（状态/数采 · 键盘控制 · 数采设置）
│   └── xr.html             # 头显里跑的 WebXR 页面（单文件，无构建）
├── relay/
│   ├── serve.py            # PC 端中继：HTTPS + WebSocket + TCP 转发
│   └── rosbag.py           # 官方 /recorder 录包（rosbridge + SFTP）
├── robot/
│   ├── bridge/             # 伺服桥接（500Hz 下发 set_end_pose）
│   ├── poses.py            # 命名位形（zero / safe，唯一真相源）
│   └── joint_move.py       # 关节空间平滑移动（库 + CLI）
├── scripts/                # 运维脚本：goto_pose / to_safe / read_state
├── tests/                  # 无头验证台（假机器人 + 假 WebXR 驱动真实页面）
├── tools/                  # 运维/诊断小工具（SFTP、SSH、TCP 状态、CDP 等）
├── docs/                   # 全部文档（见下）
├── certs/                  # 自签证书（自动生成）
├── start_tunnel.ps1        # adb reverse：头显走 USB 隧道（绕开 Wi-Fi）
└── requirements.txt
```

---

## 10. 运维脚本（在机器人上跑）

语义约定：**reset 永远指回零位（zero）**，**to_safe 指回安全位形（safe）**。

```bash
python3 scripts/read_state.py               # 只读状态：关节 / 末端位 / 电量
python3 scripts/goto_pose.py safe           # to_safe：去安全位形
python3 scripts/goto_pose.py zero           # reset：回零位
python3 scripts/to_safe.py                  # 等价于 goto_pose safe
python3 scripts/goto_pose.py zero --dry-run # 先看规划，不动
```

位形定义在 `robot/poses.py`（`zero` / `safe`），所有「去某位形」的代码共用它。

---

## 11. 常见问题

| 现象 | 排查 |
|---|---|
| 头显/控制台打不开页面 | PC 防火墙放行 8080；确认头显能 ping 通 PC 的 Wi-Fi IP；地址必须是 `https://` |
| 证书告警 | “高级 → 继续前往”；PC IP 变了就 `--cert-ip <新IP> --force-cert` 重签 |
| 页面能开但没画面 | `curl -k https://127.0.0.1:8080/stats` 看 `tcp_connected`；桥接日志看 `[cam]`；页面 diag 看 `cam.lag/q` |
| 连不上机器人 | `ping 192.168.127.10`；`Test-NetConnection 192.168.127.10 -Port 9200`；机器人上 `ss -ltn \| grep 9200` |
| 手柄没反应 | 是否已长按 X 接管；是否按住握持；用 `?raw=1` 看按钮索引 |
| A+B 不回安全位 | 先**松开握持**再长按 A+B（离合按住时会被忽略） |
| 桥接拒绝 to_safe/reset | 机器人日志出现 `[to_safe] 忽略: 位形动作进行中` = 上一次回位还没做完，等它结束 |
| 录制停不下来/一直显示 REC | 正常：在等 tar 写完（最长 60s），见 §8；不要关终端 |
| 机器人 SDK 模式切不回 | 只能用官方 WebUI / AI-X；SDK 接口不支持 |
| 视频延迟 | 已调过：分片 50ms + 浏览器播放策略，稳态约 0.2s；diag 的 `lag` 应 ≤0.18 |

---

## 12. 安全提醒

- 进入遥操作后，**人离机械臂至少一臂距离**，急停随手可及。
- 松开握持 = 锁定（机械臂原地保持），按住握持 = 解锁（跟手）。
- 桥接退出默认会把机械臂**回位**；`--no-home` 可关闭。
- **复位 / 回零前先断开 relay**，避免页面继续发 `delta` 把手臂带走。
- 官方急停（`emergency_stop`）未接入 UI；控制台“急停”是软急停（保持位置、不退出进程）。
- 软复位无效的 `PositionTrackingLost` / `PosLimitUnrecoverable`，只能走官方 WebUI 回零。
- 录制停止要等文件写完（§8）；采集期间注意机器人磁盘空间。

---

## 13. 文档（都在 `docs/`）

| 文档 | 内容 |
|---|---|
| [HANDOVER.md](docs/HANDOVER.md) | **交接文档**：现状、拓扑、启动/部署、语义、视频链路、坑与排障 |
| [MIGRATION.md](docs/MIGRATION.md) | **总梳理**：背景、四代架构演进、当前架构、关键结论、Runbook |
| [PROJECT.md](docs/PROJECT.md) | 技术细节：标定数据、坐标系、事故、三代控制、WebXR 层、工具清单 |
| [ENDPOSE.md](docs/ENDPOSE.md) | `set_end_pose` 语义、频率门槛、0.7mm 死区、位置式控制 |
| [OFFICIAL_VR_UI.md](docs/OFFICIAL_VR_UI.md) | 官方 Pico 界面 / 键位 / 链路 / 带宽调研 |
| [guide.html](docs/guide.html) | 零基础代码 + 理论指导书（数学 → 机械臂 → 代码逐段） |
| [guide_architecture.html](docs/guide_architecture.html) | **按文件读代码**：目录 → 文件 → 函数，架构逐文件导读 |
| [archive/](docs/archive/) | 历史：rosbridge 控制尝试、视觉 rosbridge 路线（均已废弃） |
