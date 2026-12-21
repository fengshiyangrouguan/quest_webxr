
# Quest WebXR 机器人遥操作

基于 **Meta Quest 浏览器 + WebXR** 的 **量子 1 号 Pro（Quanta X1 Pro）** 双臂机器人遥操作系统，用于替代官方 Pico 4 Ultra Enterprise 方案。无需在头显安装额外原生应用，通过浏览器即可完成双臂位姿映射、外设控制、三路实时图传与数据采集。

## 核心特性

* **免安装沉浸式遥操作**：支持 Meta Quest 浏览器 WebXR（`immersive-ar` 透视 / `immersive-vr`），内置头显 HUD（航向带、地平线、双臂状态、升降标尺与三路相机画面）。
* **位置式末端控制**：手部相对位移与旋转直接映射至机械臂末端，带死区过滤、断帧基准保护与速率平滑限制；机器人端 `500 Hz` 独立伺服刷新。
* **全子系统支持**：覆盖双臂、夹爪、头部云台（支持头显追踪或手柄摇杆双模式）、升降台及底盘运动控制。
* **PC 网页控制台**：提供机器人实时状态监控、键盘辅助微调及数据采集管理界面。
* **多模态数据采集**：联动机器人端官方录制服务输出标准 MCAP 数据包，并同步记录前端控制指令序列。

## 系统组成

系统由运行在三个节点上的组件协同工作：

1. **机器人端（`robot/bridge/`）**：运行在机器人本机（Ubuntu / Python 3.12），通过 `x2robot` SDK（gRPC）高频驱动双臂与外设，并编码回传三路相机视频流（H.264 / fMP4）。
2. **PC 中继与控制台（`relay/serve.py` & `web/`）**：提供 HTTPS/WSS 静态托管、WebSocket 到机器人 TCP `:9200` 的协议转发、自动自签证书签发以及 PC 后台管理页面。
3. **头显端（`web/xr.html`）**：运行在 Quest 浏览器中，采集手柄/头显位姿并渲染实时视频与 HUD。

---

## 环境准备

### 1. PC 端要求

* **操作系统**：Windows 10/11、Linux 或 macOS
* **Python**：3.10 及以上
* **浏览器**：Meta Quest 自带浏览器（头显端）；Chrome / Edge（PC 控制台）

### 虚拟环境

**方式 A：新建专用 conda 环境**

```powershell
conda create -n quest_webxr python=3.10 -y
conda run -n quest_webxr python -m pip install -r requirements.txt
conda run -n quest_webxr python relay\serve.py --port 8080 --tcp-target 192.168.127.10:9200
```

> 本机没执行过 `conda init powershell`，普通窗口里 `conda activate` 不可用；
> 用 `conda run -n quest_webxr ...`，或直接调完整路径
> `D:\software\anaconda3\envs\quest_webxr\python.exe relay\serve.py ...`。
> 想用 `conda activate quest_webxr`，先执行一次 `conda init powershell` 并重开终端。

**方式 B：标准 venv（不依赖 conda）**

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. 网络配置

推荐采用「**PC 网线直连机器人 + PC 与头显接入同一 Wi-Fi**」拓扑：

* **有线网卡（直连机器人）**：配置静态 IP `192.168.127.100`，子网掩码 `255.255.255.0`，网关留空（默认机器人有线 IP 为 `192.168.127.10`；若纯无线连接可改用机器人 Wi-Fi IP `192.168.40.10`）。
* **防火墙**：首次启动中继服务时，请允许 Python 访问局域网，或手动放行 **TCP 8080** 入站端口。

### 3. 机器人端环境（默认已预装）

* **SSH 登录**：`ssh xr@192.168.127.10`（密码 `123`）
* **SDK 路径**：`/home/xr/x2sdk/lib112b`（`x2robot` v1.1.2）
* **部署目录**：`/home/xr/quest_webxr`

---

## 快速开始

### 步骤 1：部署或更新机器人端代码（仅首次或更新时）

在项目根目录执行：

```bash
scp -r robot scripts xr@192.168.127.10:/home/xr/quest_webxr/

```

如需逐文件校验上传，可使用内置工具：

```bash
python tools/put.py robot/bridge/config.py /home/xr/quest_webxr/robot/bridge/config.py --host 192.168.127.10

```

### 步骤 2：启动机器人端桥接服务

每次机器人上电后，通过 SSH 启动后台桥接进程：

```bash
ssh xr@192.168.127.10 "cd /home/xr/quest_webxr && pkill -f '^python3 -u -m robot\.bridge\.main' 2>/dev/null; setsid nohup env PYTHONPATH=/home/xr/x2sdk/lib112b python3 -u -m robot.bridge.main --tcp 9200 --status-hz 1 >> bridge.log 2>&1 < /dev/null & echo bridge-started"

```

查看日志确认状态正常（出现 `work_mode SDK : True`、`manip_mode END : True` 及 `[TCP] 监听 :9200` 即表示就绪；未接管前显示 `[STALE]` 属正常看门狗保持状态）：

```bash
ssh xr@192.168.127.10 "tail -n 30 /home/xr/quest_webxr/bridge.log"

```

常用启动参数：

* `--no-cam`：禁用相机推流以降低带宽占用
* `--no-home`：进程退出时不自动执行双臂回位
* `--grip-rate 0`：关闭夹爪平滑限速
* **停止服务**：`pkill -f '^python3 -u -m robot\.bridge\.main'`

> **模式说明**：桥接启动后会自动将机器人切换为 `SDK` 模式与 `END_POSE` 控制模式。如需切回官方遥控模式，请通过机器人官方 WebUI 或 AI-X 界面切换。

### 步骤 3：启动 PC 中继服务

在 PC 终端进入项目根目录运行：

```bash
python relay/serve.py --port 8080 --tcp-target 192.168.127.10:9200

```

启动后终端将输出当前局域网访问地址：

```text
[serve] [https://0.0.0.0:8080](https://0.0.0.0:8080)
[serve] 控制目标 -> tcp 192.168.127.10:9200
[serve] VR 头显:    https://<PC_IP>:8080/xr
[serve] PC 控制台:  https://<PC_IP>:8080/console

```

* 若 PC 存在多张网卡导致自动探测的 IP 非头显所在网段，可手动指定并重新生成证书：
```bash
python relay/serve.py --port 8080 --tcp-target 192.168.127.10:9200 --cert-ip <PC_IP> --force-cert

```


* 服务强制使用 TLS，首次在浏览器打开时请点击 **“高级 → 继续前往”** 信任自签证书。

### 步骤 4：进入控制界面

* **Quest 头显端**：在 Quest 浏览器访问 `https://<PC_IP>:8080/xr`，点击 **「进入 VR」**，随后**长按左手 X 键约 1 秒**即可进入接管状态。
* *USB 有线调试备选*：若现场 Wi-Fi 干扰严重，可编辑并运行 `start_tunnel.ps1`（将脚本内 `adb` 路径改为本机实际路径），通过 `adb reverse` 转发端口后在头显访问 `http://localhost:8080/xr`。
* *无头显桌面调试*：在 PC 浏览器打开 `/xr` 并点击 **「桌面预览」**，可通过 `W/S/A/D/R/F` 模拟虚拟手部输入。


* **PC 控制台**：浏览器访问 `https://<PC_IP>:8080/console`，可在 **「状态 / 数采」**、**「机器人控制」**、**「数采设置」** 与 **「导航 / 地图」** 四个工作区之间切换。页面 1 还提供：**末端姿态锁**（锁定时工具世界朝向固定为「锁定安全位」的朝向，手部旋转无效、平移有效；只能在未激活态切换）、**精准控制模式**（见下）、**夹爪闭合位置**（0~1.5，闭合时夹到这个值而不是完全闭合）、**扳机阈值**（按过阈值=闭合，低于阈值−6%=张开，带回差防抖）。
* **精准控制模式**：打开腕部锁死时默认开启，也可在页面 1 手动关闭。开启后接管态下按住对应握持，用**左/右摇杆 X 轴**分别微调左/右腕 `j6`（绕工具轴的腕部滚转）；手部平移和夹爪控制不变，但**底盘、升降台以及手柄模式的头部摇杆会暂停**。腕部偏移在关闭腕部锁死、`reset`、`to_safe`、急停时归零。

---

## 操作键位说明

### 1. Quest 手柄键位

> **长按** = 持续按住 ≥ `1.0 s`；**短按** = 按下时间 < `0.35 s`。

| 按键 / 输入 | 所属手 | 功能说明 |
| --- | --- | --- |
| **握持（Grip）** | 左 / 右 | **使能离合**：按住解锁（机械臂跟随手部运动），松开锁定（原地保持）；仅在「接管」态生效 |
| **扳机（Trigger）** | 左 / 右 | **夹爪阈值开关**：按住握持（离合、跟手）时生效；扳机按过阈值 = 夹到「闭合位置」，低于阈值−6% = 张开；阈值和闭合位置在控制台页面 1 调。握住握持的瞬间按当前扳机定开/闭 |
| **左摇杆** | 左手 | **底盘移动**：前后推控制线速度，左右推控制转向角速度（精准控制模式关闭时，随时可用，死区 `0.25`） |
| **右摇杆 Y 轴** | 右手 | **升降台**：上推上升、下推下降（精准控制模式关闭时，`0.12 m/s`，随时可用） |
| **左/右摇杆 X 轴**（精准控制模式） | 左 / 右 | **腕部 j6 微调**：左右分别控制左/右腕最后一个关节；仅在腕部锁死 + 精准控制模式开启 + 接管态按住对应握持时生效；此时底盘、升降台和手柄头部摇杆暂停 |
| **头显转动 / 左手 Y + 右摇杆** | — | **头部云台**：默认跟随头显姿态；在 PC 控制台切为「手柄模式」后，按住左手 `Y` 键配合右摇杆调节 |
| **长按 X**（待机态） | 左手 | **进入接管**：双臂从零位平滑移动至安全位形（`safe`），头部左右回正 |
| **短按 X**（接管/暂停态） | 左手 | **暂停 / 恢复**：切换暂停状态（暂停期间握持离合失效） |
| **长按 X**（接管/暂停态） | 左手 | **回零并退出**：双臂回零位（`reset`）并退出接管；回零完成后头部左右自动回中 |
| **长按 A + B** | 右手 | **回安全位（`to_safe`）**：双臂回安全位形并保持接管态，不重置头部（**需先松开握持**） |
| **长按 A** | 右手 | **开始 / 结束录制**：触发或停止数据采集 |
| **长按 B** | 右手 | **丢弃录制**：终止并删除本轮正在采集的数据包 |

**URL 调试参数**：

* `?raw=1`：在 HUD 上叠加显示手柄原始按钮与摇杆数值，用于排查键位映射。
* `?yaw=<角度>`：绕竖直轴旋转操作坐标系（适用于操作员站位与机器人朝向不一致的场景）。

> **方向重锚（握持即校准）**：每次按下握持（离合）时，页面会用你**当时的头显左右朝向**
> 重新定义“机械臂前方”，所以背身进入 VR、转身面向工作方向后再握住握持，增量方向会自动校正。
> 中途转身的话，松开握持再握一次即可重锚；两只手先后握时以第一只手的时刻为准
> （避免另一只手已累积的位移被突然转向）。`?yaw=<角度>` 仍作为固定微调叠加。
> PC 端 diag 日志里有 `anchor`（度），可核对当前锚定角。

### 2. PC 控制台键盘控制

控制台顶部有 **键盘控制部位** 下拉框和 **接管使能 / 解除接管** 按钮。先点「接管使能」，键盘才会下发指令；接管后可以在**任意工作区**（包括「导航 / 地图」页）使用键盘，适合边看地图边控车。解除接管、急停、WS 断开都会自动松开机械臂并把底盘零速。按住 `Shift` 为 `0.35×` 慢速。

| 控制部位 | 按键映射 |
| --- | --- |
| **底盘** | `W`/`S` 前进/后退，`A`/`D` 左转/右转，`Q`/`E` 左移/右移（横移） |
| **升降台** | `W`/`S` 上升/下降 |
| **头部** | `W`/`S` 抬头/低头，`A`/`D` 左转/右转 |
| **左臂 / 右臂** | `W`/`S` 前后（X），`A`/`D` 左右（Y），`Q`/`E` 上下（Z），`R`/`F` 俯仰（Rx），`T`/`G` 偏航（Ry），`Y`/`H` 翻滚（Rz），`Z`/`X` 夹爪开/合 |

> 横移依赖底盘本身支持 `vel_y`；若底盘为非全向底盘，SDK 可能忽略该分量。接管使能之前按键无效。

---

## 导航 / 地图（控制台第④栏）

当前机器人（`192.168.127.10`）的 X2Robot 本地导航走 **rosbridge `ws://<robot>:9090`**，relay 直接调用，不需要改机器人桥接：

- **建图 / 定位**：`/application/request/start_build_map`、`/application/request/stop_build_map`、`/local_nav/save_mapping`、`/local_nav/cancel_mapping`、`/local_nav/local_get_map_list`、`/local_nav/get_map_info`（OccupancyGrid）；**定位开**用 `/local_nav/start_global_local`（`map_name`，加载该地图并开始定位），**定位关**用 `/application/switch_localization`（`mode=0`）。
- **导航点**：`/local_nav/get_patrol_point_by_map_name`、`/local_nav/record_point`（当前位姿）、`/local_nav/record_pose_by_select`（地图选点）、`/local_nav/delete_map_point_with_map_name`、`/local_nav/navigation_point`。
- **导航任务**：`/local_nav/pause_navigation_task`、`resume_navigation_task`、`stop_navigation_task`。
- **实时状态**：relay 订阅 `/tracked_pose`、`/local_nav/system_status`、`/navigation/status`、`/plan`、`/optimal_trajectory`、`/localization_feedback_status`，通过 WebSocket 转发给控制台。

页面提供：地图列表/刷新/加载；**地图画布**（OccupancyGrid 栅格、机器人位姿、导航点、路线、规划轨迹 `/plan` 蓝色、局部轨迹 `/optimal_trajectory` 橙色）；开始/停止/保存/取消建图、定位开关；记录当前点或点击地图＋名称/朝向记录点；导航点前往/加入路线/删除；多点路线依次导航（到达距离 < 0.18 m 自动切下一个，单点 90 s 超时）、暂停/继续/停止。键盘控车需先在顶部点「接管使能」并选「底盘」。

> **建图结束后机器人定位会停**（没有 `/tracked_pose`，也就没法记录当前点）。保存地图时控制台会自动加载新图并调用 `start_global_local` 定位；手动时先选地图→「加载地图」→点「定位 开」（带地图名）。`record_point` 保存到机器人的**当前活动地图**，所以控制台里也要加载同一张图。

---

## 数据采集与存储

在头显端**长按 A 键**或控制台点击 **「进入数采」** 即可开始录制，系统会同时启动机器人端 `/recorder` 录制完整传感器数据（MCAP）并记录前端控制指令：

* **存储路径**：
* 机器人原始包：`/home/xr/bagfiles/bags_local/<项目名>_<时间戳>.tar`（内含 `metadata.yaml` 与 `*.mcap.zstd`）。
* PC 端副本（在「数采设置」里点 **「选择…」** 弹窗选文件夹，自动填入，不用手写）：`<副本路径>/<项目名>/<时间戳>/`，包含 `episode.tar`、`episode.json`、`commands.jsonl` 与 `meta.json`。留空 / 点「清除」= 只存机器人。


* **停止录制注意事项**：触发停止或丢弃录制后，中继服务会等待机器人端将 `.tar` 文件完整落盘（最长等待 `60 s`），若配置了 PC 副本还会自动通过 SFTP 拉取文件。**停止触发后头显 HUD 会变成「● 正在保存中」并保持不动，控制台也会显示「正在保存」；只有真正落盘/下载完成后才消失。** 期间**请勿强行关闭中继终端或断开网络**，以免数据包损坏。

* **关于「帧数」与帧率**：已录制列表里的「控制指令数」是 PC 侧记录的操作指令条数（`commands.jsonl`），**不是视频帧数**；官方 MCAP 包的帧率由机器人各话题的原生频率决定（相机约 15~30fps、关节更高），**页面不能改录制帧率**。控制台数采参数里只有「宽度 / 码率」两项，它们只影响头显/控制台的 H.264 预览；帧率固定跟随相机原生（约 30fps），页面不提供设置。

---

## 语音提醒

`voice_zh_final/` 下的 wav 由 relay 通过 `/voice/<文件名>` 提供，XR 页面在这些时刻播放：

| 时刻 | 语音 |
|---|---|
| 进入接管（长按 X） | 机械臂激活 |
| 退出接管 / 控制台回零·安全位·急停导致的释放 | 机械臂解除激活 |
| 开始录制 | 录制已开始 |
| 停止录制触发、等待落盘时 | 录制保存中，请保持静止 |
| 录制真正结束 | 录制已结束 |
| 丢弃本轮录制完成 | 本轮录制已丢弃 |

控制台 **「状态 / 数采」页（页面 1）** 里有「语音提醒」一行：**开启/关闭、音量滑块、试听**。
设置保存在 relay（`voice_on` / `voice_volume`），所有页面实时同步；XR 用 Web Audio 预加载，
第一次点「进入 VR」时解锁音频。替换语音时保持 `voice_zh_final/` 里的文件名不变即可。

---

## 目录结构

```text
quest_webxr/
├── web/
│   ├── xr.html             # Quest WebXR 遥操作与 HUD 前端（单文件免构建）
│   └── console.html        # PC 后台监控、键盘控制与数采管理界面
├── relay/
│   ├── serve.py            # PC 中继服务（HTTPS / WSS / TCP 转发 + 导航 API）
│   ├── nav.py              # 机器人本地导航 rosbridge 客户端
│   └── rosbag.py           # 机器人端录包控制与 SFTP 同步模块
├── robot/
│   ├── bridge/             # 机器人端 500Hz 伺服桥接与多路视频推流
│   ├── poses.py            # 命名关节位形定义（zero / safe）
│   └── joint_move.py       # 关节空间 smoothstep 插值运动库
├── scripts/                # 机器人端运维脚本（状态读取 / 回安全位 / 回零）
├── tools/                  # 远程部署、SSH 执行与诊断工具集
├── tests/                  # 无头仿真与渲染验证测试台
├── docs/                   # 架构演进、接口标定与交接文档
├── start_tunnel.ps1        # Quest USB adb 端口转发辅助脚本
└── requirements.txt        # PC 端 Python 依赖

```

## 机器人端常用运维脚本

以下脚本需在机器人本机 `/home/xr/quest_webxr` 目录下运行（需先停止占用的控制客户端）：

```bash
PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/read_state.py               # 查看关节角、末端位姿与状态
PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/goto_pose.py safe           # 平滑移动至安全位形
PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/goto_pose.py zero           # 平滑回零位
PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/goto_pose.py zero --dry-run # 仅预览运动规划轨迹

```

---

## 安全规范与常见问题

### 安全须知

1. **保持安全距离**：进入接管模式后，人员应与机械臂保持至少一臂以上距离，并确保物理急停开关触手可及。
2. **先断流再复位**：执行机器人端复位或手动运行 `goto_pose.py` 前，请先在网页端退出接管或断开 `relay/serve.py`，防止残留控制帧在复位后拉动机械臂。
3. **软急停与硬急停**：PC 控制台的「急停」按钮为软件位置保持（不退出桥接进程）；若触发底层硬件限位锁定（如 `PosLimitUnrecoverable`），需通过机器人官方 WebUI 执行回零恢复。
4. **控制权互斥**：避免同时使用 Quest 头显与 PC 控制台的键盘微调功能控制同一机械臂。

### 常见排查

| 现象 | 排查方式 |
| --- | --- |
| **浏览器无法打开页面** | 确认访问协议为 `https://`，检查 PC 防火墙是否放行 `8080` 端口，确保头显与 PC 处于同一局域网。 |
| **进入 VR 后无相机画面** | 访问 `https://127.0.0.1:8080/stats` 检查 `tcp_connected` 是否为 `true`；查看机器人 `bridge.log` 中的 `[cam]` 初始化输出。 |
| **手柄按键或握持无响应** | 确认已长按左手 `X` 键进入「接管」态；可在 URL 后拼接 `?raw=1` 查看实时原始按键读数。 |
| **长按 `A+B` 无法回安全位** | 需先松开左右手的握持键（离合处于按住状态时系统会主动忽略 `A+B` 指令）。 |
| **结束录制后长时间显示 `REC**` | 属于正常落盘等待（最大 `60 s`），若开启了 PC 副本同步还需等待网络传输完成，请勿提前中断服务。 |

---

## TODO

PR #1 已处理 H.264 新 init 转发、晚连页面等待 `moof` 对齐以及客户端 MSE 重建；以下为后续待办：

- [ ] **更新 init 缓存**：`relay/serve.py` 的 `_cache_init()` 和 `robot/bridge/tcp_input.py` 的 `init_lines` 当前只缓存第一次 init。相机编码器重建（例如通过 `cam_cfg` 改分辨率/码率）后，后续晚连页面仍会拿到旧 init；需要在新 init 到来时覆盖缓存。
- [ ] **保证 init 先于视频发送**：桥接 `tcp_source` 当前先把新 TCP 连接加入广播集合，再在子线程发送 init，相机线程可能抢先发出视频片段。请在发送 init 前不要把连接加入广播集合，或用同一把锁保证顺序，避免 relay 的 init 缓存被视频片段污染。
- [ ] **背压时保护 init**：`TcpForwarder._broadcast()` 队列满丢队首时可能丢掉 init；同时 `has_init` 不会回退。建议把 init 当控制消息优先发送，或丢弃后重置状态并重新发送 init。
- [ ] **补充 H.264 对齐测试**：用合成的 `ftyp`/`moov`/`avcC`/`moof`/`mdat` 数据覆盖晚连、重发 init、队列丢包后的重新对齐；现有测试没有覆盖这条链路。
- [ ] **确认首帧关键帧**：`moof` 只保证分片边界，不保证该分片从 IDR 开始；请验证晚连/重连后的首帧，必要时等待下一个关键帧。
- [ ] **释放旧 MSE 资源**：`resetMse()` 重建时 revoke 旧 object URL / close 旧 MediaSource，避免频繁重连时积累旧资源。
