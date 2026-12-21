# 交接文档

> 项目：`quest_webxr` —— 用 **Meta Quest + WebXR** 遥操作「量子 1 号 Pro（Quanta X1 Pro / ex001）」双臂机器人，
> 替代官方 Pico 4 Ultra Enterprise 方案。
> 最后更新：2026-11-30。代码在 `E:\project\XSquareRobot\quest_webxr`（有 git 历史）。

---

## 1. 现在到什么程度

| 模块 | 状态 |
|---|---|
| 机器人桥接 `robot/bridge/` | ✅ 已重构为 12 个模块，机器人上部署并运行 |
| PC 中继 `relay/serve.py` | ✅ aiohttp + TLS，8080 端口，转发控制 + 状态 + H.264 |
| VR 头显页 `web/xr.html` | ✅ 手柄遥操作、状态机、HUD、三路视频（MSE） |
| PC 控制台 `web/console.html` | ✅ 3 工作区：状态/数采、键盘控制、数采设置与管理 |
| 视频 | ✅ H.264 三路 **30fps**（头 1280×720，左右 640×480，合计 ~7 Mbps） |
| 数采 | ✅ PC 侧录制控制指令（JSONL）+ 列表/删除 |
| 头显里实际体验 | ⚠️ 待现场确认（30fps/AR 透视只在 PC 无头浏览器验证过） |

**网络现状**

| 设备 | 地址 | 说明 |
|---|---|---|
| 机器人有线 | `192.168.127.10/24` (`enp171s0`) | 直连 PC，1~2ms |
| 机器人 Wi-Fi | `192.168.40.34/24` (`wlo1`) | 官方栈在用 |
| PC 有线 | `192.168.127.100/24`（静态） | 与机器人直连 |
| PC Wi-Fi | `192.168.40.36/24` | 头显走这个 |
| 头显 | `192.168.40.x` | Quest 浏览器 |

---

## 2. 数据流与端口

```
头显 / PC 浏览器
   │  wss://192.168.40.36:8080/ws   (TLS 自签)
   ▼
relay/serve.py  (PC, 端口 8080)
   │  TCP 192.168.127.10:9200      (JSON 行)
   ▼
robot/bridge    (机器人本机, gRPC localhost:50051)
   │
   ▼
机械臂 / 夹爪 / 头 / 升降 / 底盘 / 相机
```

| 端口 | 服务 |
|---|---|
| 8080 | relay（TLS + 静态页 + WS） |
| 9200 | 桥接 TCP |
| 50051 | x2robot gRPC |
| 9090 | rosbridge（官方栈） |
| 22 | SSH（`xr` / `123`） |
| 80 | 官方 WebUI |

证书：`certs/server.crt`，SAN 含 `192.168.40.36` 与 `localhost`（relay 启动时自动检查/重签）。

---

## 3. 仓库结构

```
quest_webxr/
├── web/
│   ├── xr.html            # VR 头显页（单文件）
│   └── console.html       # PC 控制台（单文件，3 工作区）
├── relay/serve.py         # PC 中继（aiohttp）
├── robot/
│   ├── bridge/            # 12 个模块（mixin 组合）
│   │   ├── config.py      # 常量（相机/伺服/限位等）
│   │   ├── math3d.py      # 四元数/距离
│   │   ├── core.py        # Bridge：状态+生命周期+位置接口
│   │   ├── servo.py       # 500Hz 位置模式
│   │   ├── reader.py      # 100Hz 回读
│   │   ├── peripherals.py # 夹爪/头/升降/底盘
│   │   ├── camera.py      # 三路相机取流
│   │   ├── h264.py        # GStreamer -> H.264 fMP4
│   │   ├── reset.py       # reset(→zero) / to_safe(→safe)
│   │   ├── status.py      # 状态字典
│   │   ├── tcp_input.py   # TCP 协议 + 广播 + init 缓存
│   │   └── main.py        # 入口 `python -m robot.bridge.main`
│   ├── poses.py           # 命名位形（zero/safe）
│   └── joint_move.py      # 关节平滑移动（库+CLI）
├── scripts/               # goto_pose / to_safe / read_state
├── tests/                 # xr_cam_repro（无头验证台）+ _stub
├── tools/                 # 21 个运维/诊断工具
├── docs/                  # 文档（含 ref/ 历史）
├── certs/                 # 自签证书
└── robot.json             # 机器人 IP
```

---

## 4. 启动 / 部署 / 停止

### 4.1 部署到机器人（改动 `robot/` 或 `scripts/` 后）

```bash
scp -r robot scripts xr@192.168.127.10:/home/xr/quest_webxr/
# 或沿用 tools/put.py 逐文件（SFTP + md5 校验）
```

机器人上已装：`gstreamer1.0-plugins-bad/ugly`、`gstreamer1.0-vaapi`、`vainfo`。

### 4.2 启动桥接（机器人）

```bash
cd /home/xr/quest_webxr
nohup env PYTHONPATH=/home/xr/x2sdk/lib112b python3 -u -m robot.bridge.main \
  --tcp 9200 --status-hz 1 > bridge.log 2>&1 &
```

- 成功标志：日志出现 `work_mode SDK: True`、`manip_mode END: True`、
  `[cam] left/head/right 编码器: vah264enc`，`ss -ltn` 有 9200。
- 桥接会把机器人切到 **SDK 模式** 并保持当前位置（END_POSE）。
- `--no-cam` 可关视频；`--no-home` 退出时不回位。

### 4.3 启动 PC 中继

```bash
python relay/serve.py --port 8080 --tcp-target 192.168.127.10:9200
```

- TLS 默认开启；`--no-tls` 仅调试（WebXR 需要 https）。
- 验证：`https://127.0.0.1:8080/stats` 返回 `tcp_connected: true`。

### 4.4 访问

| 用途 | 网址 |
|---|---|
| PC 控制台 | `https://192.168.40.36:8080/console` |
| VR 头显 | `https://192.168.40.36:8080/xr` |
| 根路径 | `https://192.168.40.36:8080/` → 控制台 |
| 本机 | `https://localhost:8080/console` |

首次访问接受自签证书（高级 → 继续前往）。

### 4.5 停止

```bash
# 机器人
pkill -f '^python3 -u -m robot\.bridge\.main'
# PC（按端口找进程）
```

---

## 5. 控制语义（必须统一理解）

| 词 | 含义 | 实现 |
|---|---|---|
| **reset** | 回零位 `zero=[0,0,0,0,0,0]` | 桥接 `request_reset()`，关节平滑移动 |
| **to_safe** | 回安全位形 `safe=[0,0.9,-0.38,0,0,0]` | `request_to_safe()` |
| **homing（官方）** | 所有关节回 home | `robot.robot_control.homing()`，~1.8s，**未接入 UI** |

### 5.1 VR 手柄

| 操作 | 行为 |
|---|---|
| 长按 X（待机） | 接管：发 `to_safe`，进入 takeover；**头部左右回正（yaw=0）** |
| 短按 X（接管/暂停） | 暂停 ↔ 恢复（暂停时离合无效） |
| 长按 X（接管/暂停） | 发 `reset`（回零）+ 退出接管；头部保持可动，回零完成后左右回中 |
| 长按 A+B | 发 `to_safe`，**保持接管态**（不碰头部）；**离合按住时忽略**，先松开握持 |
| 长按 A / 长按 B | 录制开关 / 丢弃本轮录制 |
| 握持 | deadman：按住才跟手（仅 takeover 态） |
| 扳机 | 夹爪阈值开关：按过阈值=夹到「闭合位置」，低于阈值−6%=张开；阈值/闭合位置在控制台页面 1 调 |
| 左摇杆 / 右摇杆 Y | 底盘 / 升降台（精准控制模式关闭时） |
| 左/右摇杆 X（精准控制模式） | 腕部锁死时微调左/右腕 j6；此时底盘、升降台、手柄头部摇杆暂停 |
| 头部 | 头显模式跟随头显；手柄模式按住 **Y** + 右摇杆 |

头部控制模式由 PC 控制台切换，relay 广播 `head_mode` 到头显。

> **A+B 要求离合已松开**：离合按住（机械臂正在跟手）时 A+B 会被忽略——先松开握持让机械臂
> 锁定在原地，再长按 A+B 回安全位。控制台按钮的 `reset / to_safe / 急停`
> 会让头显页回到**未激活**，不是“暂停接管”；其中 `reset` 还会在机械臂回零完成后
> 把头显页的头部左右回中（与长按 X 退出接管一致），`to_safe` / 急停不动头部。

**头部基准（与机械臂解耦）**

- 桥接的 `reset` / `to_safe` **只动机械臂**，不再把头部置 0（`request_reset` 不再
  `set_head(0, 0)`）；头部回正由头显页在“进入接管”和“退出接管 + 回零完成”两处补发。
- 桥接 `head_loop` 在关节位形运动（`resetting`）期间照常以 50Hz 下发头部目标；所以长按 X
  接管后，机械臂去 safe 的那几秒里头部已经可以自由跟随，不会再“运动期间不受控”。
- 进入接管时头部**左右回正**：页面立刻发一次 `head(yaw=0)`，并在 `to_safe` 完成后再补一次
  （旧版桥接会丢掉回位期间的头部指令）。俯仰保持不变。
- 切换头部控制模式只换参考系，不给头部发位移。
- 退出接管（长按 X → `reset`）时头部继续保持可动；等 `status.aux.pose_moves` 增加
  （= 桥接完成一次关节位形动作）后，页面才把机器人头部 **yaw 回中（0）**、左右基准归 0
  （俯仰保持不变），HUD 左右随之归 0。
- 位形运动期间**离合失效**（`updateArm` 直接返回）：避免回位一结束就被“旧基准 + 手部增量”
  拉回运动前的位置；动作结束后重新按住握持，即以安全位/零位为新基准。
- 头部 yaw 限位从 X1 标称 ±1.20 收到 **±1.12**（两侧各约 4.6°）：实测左右顶到极限时电机
  有异响。页面 `CFG.HEAD_YAW_MAX` 与桥接 `config.HEAD_YAW_MAX` 同值。
- HUD 的航向带和底部“俯仰”显示的是**相对基准**的量，不是绝对 HeadPose。

**夹爪限速**

桥接把夹爪目标按 `GRIP_RATE=3.0`（单位/秒）逼近，不再一次跳到位；全行程 1.5 约 0.5s。
`--grip-rate` 可调，`0` = 关闭限速。只对收到过指令的一侧下发，启动/单侧指令不会误拉另一只。

### 5.2 PC 控制台

- **① 状态/数采**：双臂状态、设备连接、回零/安全位/急停、进入数采、头部模式、语音提醒（开关/音量/试听）、
  末端姿态锁、精准控制模式、夹爪闭合位置/扳机阈值、三路画面
- **② 机器人控制**：底盘/左臂/右臂/升降台/头部 五个独立按钮；WASD + 机械臂 QE/RF/TG/YH/ZX；Shift 慢速
- **③ 数采设置**：项目名 / 副本保存路径（用「选择…」弹窗选文件夹）/ 头部宽度 / 码率；已录制列表 + 删除
- **④ 导航 / 地图**：地图列表/加载、OccupancyGrid 画布、建图/定位、导航点增删/记录/前往、多点路线、规划轨迹；
  顶部「接管使能/解除接管」+ 键盘部位下拉（全工作区生效）；底盘中 `Q/E` 横移（桥接 `ChassisVelocity.vel_y`）
- **导航后端**：`relay/nav.py` 通过 rosbridge `ws://<robot>:9090` 调用 `/application/request/*build_map`、
  `/application/switch_localization`、`/local_nav/local_get_map_list`、`/local_nav/get_map_info`、
  `/local_nav/record_point|record_pose_by_select|delete_map_point_with_map_name|navigation_point`、
  `/local_nav/start_global_local`（定位开：加载 `map_name` 并开始定位；`SwitchLocalization` 只切模式，
  建图停止后直接调它可能返回失败）、`/local_nav/save_mapping|cancel_mapping|pause|resume|stop_navigation_task`；
  `serve.py` 订阅 `/tracked_pose`、`/local_nav/system_status`、`/navigation/status`、`/plan`、
  `/optimal_trajectory`、`/localization_feedback_status`，转成 `nav_*` WS 消息给控制台。
- **语音提醒**：wav 在 `voice_zh_final/`，relay 路由 `/voice/{name}`；`voice_on` / `voice_volume`
  存 settings，`/api/action voice_cfg` 广播；XR 用 Web Audio 预加载（进入 VR 点击时 resume），
  触发点见 README「语音提醒」。
- **末端姿态锁 / 精准控制 / 夹爪阈值**：`arm_lock` / `precision` / `grip_close` / `grip_threshold` 存 settings，
  `/api/action arm_cfg` 广播；锁定只能在 XR `idle` 时切换（relay 用 `xr_mode` 门控，
  桥接在有 grab 时忽略作为兜底）。锁定时桥接 servo 把姿态目标固定为 `LOCK_QUAT`（精准模式下再叠加 `wrist_offset`）
  （`robot/poses.py`，对应 `POSES["safe_lock"]`），位置照常跟手；`to_safe` 在锁定态用
  `safe_lock`，正常态仍用 `safe`。精准控制模式在锁定安全位姿态上叠加工具 z 轴偏移：
  XR 左右摇杆 X 轴发送 `wrist` 增量，桥接 `wrist_offset` 限幅 `WRIST_LIMIT`；仅接管态、
  按住对应握持时生效，模式开启期间底盘/升降台/手柄头部摇杆不处理；`reset`/`to_safe`/急停
  清偏移。夹爪按阈值二值化，带 6% 回差，闭合目标 = `grip_close`。
  XR 页面在 `setMode` 时把 `idle/takeover/paused` 发给 relay，控制台据此禁用锁定开关。

---

## 6. 视频链路（H.264）

**为什么不用 JPEG**：JPEG 每帧大、占带宽；H.264 同画质省 ~20 倍。

```
相机 SDK 流 (30fps JPEG)
   │  robot/bridge/camera.py（每路一个线程）
   ▼
h264.py  GStreamer:
  appsrc(jpeg) → jpegdec → videoconvert → videoscale → vah264enc
              → h264parse → mp4mux(fragment 100ms) → appsink
   │  {"type":"h264","cam":"head|left|right","data":"<base64 fMP4>"}
   ▼
relay 原样转发 + 缓存 init 段
   ▼
浏览器 MediaSource + SourceBuffer('video/mp4; codecs="avc1.xxxxxx"')
```

实测参数（`robot/bridge/config.py`）：

| 参数 | 值 |
|---|---|
| `CAM_FPS` | 30（SDK 流原生） |
| 头部 | `CAM_W=1280`（原生 1280×720；1920 是插值，已放弃） |
| 左右 | `CAM_W_ARM=640`（640×480） |
| 码率 | 头 4000 kbps，左右 1500 kbps |
| `CAM_GOP` / `CAM_FRAG_MS` | 30 帧 / 50 ms（30fps 下实际约 2 帧 = 66ms 一片） |

**关键坑（都踩过）**

1. `vajpegdec`（VAAPI 硬解）**不支持这批相机的 JPEG**，必须用 `jpegdec` 软解；编码仍走 `vah264enc`。
2. `mp4mux` 的 init 段（ftyp+moov，含 avcC）**只发一次且跨多个 chunk**：
   - 桥接把 init 拼成一段缓存，新客户端连上补发；
   - relay 也缓存并给新浏览器补发；
   - 浏览器累积到出现 `avcC` 才建 MSE。
3. relay 的 `asyncio.open_connection` 默认 **64KB 行上限**，1080p 关键帧的 base64 行会超 →
   `readline()` 抛错 → 每秒断一次。已改为 `limit=8MB`。
4. fMP4 时间戳不一定从 0 开始：播放要 seek 到 **直播沿**（最后一段 `buffered` 的末尾 −0.10s），
   `LIVE_LAG=0.10` 必须 ≥ 一个分片（50ms，30fps 下实际约 66ms）+ 余量。落后超过 **0.18s** 就拉回
   （更早是 0.50s，那个阈值会让抖动后的延迟一直挂在 ~0.5s），另有 100ms 定时兜底。
   拿 `buffered.start(0)/end(0)` 当目标会把播放头拉回旧数据。
5. 相机流是 30fps，**不要在代码里再按时间戳限帧**（`next()` 间隔恰好 1/30，抖动会误丢帧）。
6. **`mp4mux fragment-duration` 的单位是毫秒，不是纳秒**。曾按纳秒传 `100_000_000`（≈27.8h），
   等于不按时间切片、只在关键帧切；`CAM_GOP=30` @30fps 正好 **1 秒一片**，muxer 要收满整秒
   才吐数据 → 头显里固定 **1~2s 画面延迟**。现在传 `CAM_FRAG_MS`（50）本身；
   30fps 下 muxer 按帧对齐，实际是 **2 帧（≈66ms）一片**。
   验证方法：抓 10s 流解析 `moof/tfdt`，相邻片段应差 ≈0.066s（100ms 时是 0.100s）。
7. **relay 的 WS 广播不能在机器人读循环里串行 `await ws.send_str`**。一个慢客户端
   （典型是 PC 控制台软解三路）会把读循环堵死 → 机器人 TCP 发送缓冲填满 →
   **所有客户端一起黑屏/只剩 init**。现在每个客户端一个 `asyncio.Queue` + 独立发送任务，
   队列满只丢该客户端的旧视频（`/stats` 的 `drop` 会涨），`status_rx` 必须持续增长。
8. 头部单独 `head_loop` @50Hz：原先 head 和夹爪/升降/底盘/回读挤在 20Hz 的 `aux_loop`，
   转头指令最多 50ms 才被消费一次，表现是一顿一顿；页面端 `head` 的死区也从 0.02rad
   降到 0.006rad（≈0.34°）。
9. 左右相机小窗是**独立 3D quad @30fps**，HUD 只画边框/`左`/`右`并用 `clearRect` 清掉暗角；
   若把视频画进 HUD 画布，只有 8Hz。头/左右纹理都只在 `<video>.currentTime` 变化时才
   `texImage2D`（源 30fps，渲染 72/90Hz，不要每帧重复拷贝）。三路都必须在页面解码，
   否则 HUD 的左右小窗只能是黑框。
10. **底盘和夹爪也必须独立线程**：`aux_loop` 被每 0.5s 的 3~4 个回读 RPC 拖到 ~12Hz。
    底盘速度指令间隔一抖底座就一冲一冲（`chassis_loop` 30Hz 定频重发）；
    夹爪限速斜坡同理（`grip_loop` 30Hz）。桥接 status 行里的
    `aux_hz / chassis_hz / grip_hz` 可用来确认三个线程都在跑
    （实测 aux≈12、chassis=30、grip=30；`aux_loop` 只负责升降和回读）。

---

## 7. 数采

**结论（2026-11-30 实测）**

- SDK 的 `robot.action_data_collection.get_vr_*_stream()` 五路流只在**官方 Pico VR 遥操作**
  运行时才有数据；Quest 自研链路下五路全部 `DEADLINE_EXCEEDED`（`tools/dc_probe.py` 实测），
  不能再当数采来源。
- 真正能用的是机器人常驻 `/recorder` 节点的服务 `/bag_recorder/recorder_act`
  （`protocol/srv/RecorderAct`）：`START_RECORD=1` / `STOP_RECORD=3`，`task_type=0`
  （DATA_COLLECTION）、`bag_process_mode=1`（LOCAL_ONLY）。它订阅了全部关节/末端/夹爪/
  相机/深度/音频话题，录出来是 `/home/xr/bagfiles/bags_local/<bag>.tar`，tar 内是
  `<bag>/metadata.yaml` + `<bag>_0.mcap.zstd`。
- 3 秒约 **33MB**（原生相机/深度/点云都录）；1000 帧（33s）约 350MB，注意机器人磁盘。

**PC 控制台 / 头显怎么接的**

- 「进入数采」或头显长按 A → `POST /api/action {"action":"record_start"}`：
  1. 起官方 `/bag_recorder/recorder_act`（bag 名 `<project>_<时间戳>`）；
  2. 同时写 PC 侧 `commands.jsonl`（页面下发的控制指令，~80Hz，用于精确对齐）；
  3. 录制**手动停止**，没有帧数/时长限制。
- 停止：先 STOP_RECORD，**同时广播 `rec_state saving:true`**（头显 HUD 显示「正在保存中」、
  控制台显示「正在保存」，保持到真正完成）；`备份路径`（控制台「选择…」弹窗，`pick_folder`）
  填了才通过 SFTP 把 tar/json 拉到 PC：
  `recordings/<project>/<timestamp>/episode.tar` + `episode.json` + `commands.jsonl` + `meta.json`；
  留空则只保留机器人 `bags_local`，PC 只留一个小的 `meta.json`/`commands.jsonl` 目录用于列表。
  下载前会等 tar 大小达到 json 里的 `file_size` 且稳定，避免半包；完成后广播 `saving:false`。
- 列表/删除：`GET/DELETE /api/recordings`；删除会同时删机器人 `bags_local` 里的 tar/json。
- 头显长按 A / 长按 B = 开始/停止、丢弃本轮（`record_discard`）。
- 设置映射：`project`→bag 名；`path`→PC 副本目录（留空=不下载；控制台「选择…」弹窗选，
  relay 用 `/api/action pick_folder` 在本机弹目录框，仅允许本机请求）；
  `width/bitrate` 只作用于头显预览的 H.264，不影响官方包（官方包录原生话题）。
  帧率固定跟随相机原生（约 30fps），页面不提供设置——`RecorderAct` 没有帧率字段。
- 工具：`tools/bag_act.py`（start/stop/inventory）、`tools/dc_probe.py`（只读探测五路 VR 流）。

**官方 WebUI 的数采设置**

官方数据采集是云端 job/task 体系：任务类型（采集/分发/评测）、operator/device、episode、QC、
repack（`rl_oss_repack` 转 RLDS/LeRobot）和上传（rsync/OSS/S3）。本地只用到其中的
`/bag_recorder/recorder_act` 录包；PC 控制台的项目/项目路径（副本）是我们自己的轻量封装，
不等同于云端任务字段。

---

## 8. 安全 / 事故教训

- `set_end_pose` 是「绝对目标 + 控制器插值」，必须 ≥300Hz 持续下发（当前 500Hz，实测 485~490）。
- **`set_joint_positions` 是直接过去**，一次性下发大角度差会全速甩（出过事故）。必须按 50Hz 自插值
  （`robot/joint_move.py` 的 `move()`）。
- 急停按钮 = 桥接 `soft_stop()`（双臂保持当前位置，不退出进程）；官方急停是
  `robot_control.emergency_stop()`（未接入 UI）。
- 看门狗 0.3s 无输入 → 保持位置。
- 桥接退出会切回 END_POSE；复位/回位前先断开 relay，避免控制冲突。
- 机器人 SDK 模式**无法通过 SDK 切回**（`set_work_mode(IDLE)` 被拒：
  "Only SDK mode is supported via this interface currently"），需用 **AI-X / 官方 WebUI** 切回。

---

## 9. 已知问题 / 待办

1. **头显里实际帧率/延迟未验证**（PC 无头浏览器是软解，只能作参考；Quest 硬件解码应更好）。
2. **AR 透视背景未在头显验证**：`immersive-ar` + `alpha-blend` 已在代码里，无头浏览器测不了。
3. 头部相机原生只有 **1280×720**，要 1080p 只能插值（已放弃）。
4. 部署是手动的（SFTP），没有 systemd/开机自启；重启后要重新起桥接。
5. 数采「帧数」设置已去掉，录制改为手动停止；副本保存路径可留空（只存机器人）。
6. 官方 `homing()` 未接入手柄/控制台按钮。
7. 官方五路 VR 数采流在 Quest 链路下为空；已改用 `/recorder` 录包（见 §7）。
   官方包体积大（3s≈33MB），长期采集要定期清理机器人 `bags_local`。
8. 键盘控制机械臂的手感（步长/速度）待真机调。
9. `robot/bridge/main.py` 有**未提交**改动（用户把 `br` 改名 `bridge`、加类型标注），不要覆盖。
10. 控制台三路画面在 PC 软解下可能低于 30fps（头显硬件解码不受影响）。
11. **视频换 WebRTC（TODO，目标 ~0.12~0.15s）**：MSE 方案的下限约 0.18~0.2s（50ms 分片 + 播放缓冲）。
    需要：① 机器人 `h264.py` 去掉 `mp4mux`，改为**逐帧输出 H.264 AU（带 PTS）**，否则
    100~200ms 的分片延迟消不掉；② robot→PC 视频改**二进制帧**（控制指令仍走 JSON）；
    ③ PC 侧加 WebRTC 分发（`webrtcbin` / `aiortc` / `mediasoup` / Pion 任一），SDP 信令复用
    现有 `/ws`；④ 页面改 `RTCPeerConnection`，接收端用 `playoutDelayHint` /
    `jitterBufferTarget` 把抖动缓冲压到 ~0；⑤ 头显与 PC 最好同网段（USB/adb 或 PC 热点），
    跨网段要 ICE/TURN。保留 MSE 作为回退。

---

## 10. 排障手册

| 现象 | 排查 |
|---|---|
| 头显/控制台看不到画面 | `/stats` 的 `tcp_connected`；`python tools/cam_ws_check.py wss://127.0.0.1:8080/ws 5` 看三路分片；桥接日志 `[cam]` |
| 头部看不到、左右能看 | 头部码率高/关键帧大：确认 relay 已升级（readline limit 8MB）；确认 init 段补发逻辑 |
| 画面卡顿 | 桥接 `[cam] xxx fps` 是否到 30；relay 是否被慢客户端阻塞（`ws_clients`）；浏览器 `buffered`/`readyState` |
| 连不上机器人 | `ping 192.168.127.10`；`Test-NetConnection -Port 22/9200`；`ss -ltn | grep 9200`；机器人是否在 SDK 模式 |
| 证书告警/页面打不开 | 证书 SAN 是否含访问用的 IP（`--cert-ip`）；重新 `--force-cert` |
| 手柄没反应 | 是否已“接管”（长按 X）；握持是否按住；`?raw=1` 覆盖层看按钮索引 |
| 桥接 1 秒一断 | 检查 relay 的 `readline` limit；检查客户端是否积压（`ws.transport` 在 aiohttp 3.14 不存在，已用 `_writer.transport`） |
| `Sdk mode is not running` | 先 `system.set_work_mode(SDK)` |
| `Control mode is not set` | 先 `set_manipulator_control_mode(...)` |

### 无头验证（不需要头显）

```bash
python tests/xr_cam_repro.py --takeover --grip --trig
python tests/xr_cam_repro.py --hud-out docs/hud_render.png --settle 4   # 导出 HUD 效果图
```

---

## 11. 关键提交（git log）

| 提交 | 内容 |
|---|---|
| `b4db2f8` | 重构前基线 |
| `196e6c7` / `7369c46` | P1 分层 / P2 拆分桥接 |
| `b807c5d` | P3-P5 位形、脚本、文档 |
| `dbcb112` | aiohttp 替换手写 WebSocket/TLS |
| `26b2f38` | 语义统一：reset=zero，to_safe=safe |
| `8cf7916` / `0d78fdb` | PC 控制台（3 工作区 + 三路画面 + 数采） |
| `f5c6ccf` | 头部 1080p（后改回原生）+ AR 透视背景 |
| `6f5e241` | 视频改 H.264/MSE |
| `a456f19` | 修 relay 两个致命 bug（行上限 / .transport） |
| `0231df2` | 三路相机 30fps |

---

## 12. 想改什么，动哪里

| 需求 | 文件 |
|---|---|
| HUD 布局/文字 | `web/xr.html` 的 `drawHudTexture` |
| 手柄按键/状态机 | `web/xr.html` 的 `readGamepad` / `updateArm` / `updateMode` |
| 控制台界面/键盘 | `web/console.html` |
| 协议/新指令 | `robot/bridge/tcp_input.py` + `relay/serve.py` |
| 相机/编码参数 | `robot/bridge/config.py`（CAM_*） |
| 相机取流/管线 | `robot/bridge/camera.py`、`h264.py` |
| 位形 | `robot/poses.py` |
| 伺服/安全 | `robot/bridge/servo.py`、`core.py` |
| 数采 | `relay/serve.py`（Recorder / API） |
| 部署脚本 | `tools/put.py`、SSH |

---

## 13. 凭据与路径

| 项 | 值 |
|---|---|
| 机器人 SSH | `xr@192.168.127.10` / 密码 `123` |
| SDK | `/home/xr/x2sdk/lib112b`（x2robot 1.1.2） |
| 项目部署 | `/home/xr/quest_webxr` |
| 桥接日志 | `/home/xr/quest_webxr/bridge.log` |
| 机器人型号 | `quanta_x1`（`xr-msi-ex001-585`） |

---

*本文档随代码走；改完重要逻辑记得回来更新 §5/§6/§9。*
