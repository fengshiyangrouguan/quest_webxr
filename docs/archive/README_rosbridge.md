# rosbridge 路线（取代 SDK 与 UDP 桥接）

机器人 `192.168.40.10:9090` 跑的是 **rosbridge_suite**（WebUI 用 roslib.js + CBOR 连它）。
浏览器可以直接发布 / 订阅 ROS 话题，于是：

- **不需要 x2robot SDK**（它是 `manylinux` Linux-only wheel，Windows 上装不了）
- **不需要 PC 桥接进程**
- Quest 浏览器 → `ws://192.168.40.10:9090` → 机器人原生控制器

## 1. 为什么这条路成立

官方的 VR 遥操作链路是：

```
Pico app ──私有协议──> xr_vr_driver_ros_node ──PoseStamped──> /databridge ──> 控制器
```

`xr_vr_driver_ros_node` 的**唯一职责**就是把头显位姿翻译成 ROS 话题。
我们把这一个节点换掉即可，下游全不动。

实测（`rosapi_query.py node --name /xr_vr_driver_ros_node`）：

| 方向 | 内容 |
|---|---|
| 发布 | `/vr/cmd/{left,right,head}_pose_world`、`/vr/cmd/{left,right,head}_pose_related`、`/joy_trigger/state/{left,right}`、`/vr_driver/status`、`/vr_driver/start_control`、`/vr/body_tracking/pelvis_pose`、`/vr_driver/controller_status/*` |
| 订阅 | 仅 `/vr/cmd/{left,right}_controller_vibration`（力反馈回传） |
| 服务 | `/vr/meta_quest_control/trigger`（`std_srvs/SetBool`） |

`/databridge` 订阅了上述全部 VR 命令话题，是真正的控制中枢：

| 话题 | 类型 | 谁在订阅 |
|---|---|---|
| `/vr/cmd/left_pose_world` | `geometry_msgs/PoseStamped` | `/databridge` |
| `/vr/cmd/right_pose_world` | `geometry_msgs/PoseStamped` | `/databridge` |
| `/vr/cmd/head_pose_world` | `geometry_msgs/PoseStamped` | `/databridge` |
| `/vr/cmd/*_pose_related` | `geometry_msgs/PoseStamped` | `/databridge` |
| `/joy_trigger/state/left` | `protocol/JoyTriggerState` | `/databridge` |

> `/left_arm/vr_pose_command/world`（`CustomPoseStamped`）是 **databridge 的输出**，不是输入，别发错。

## 2. 接管门控（待确认顺序）

| 接口 | 类型 | 推测用途 |
|---|---|---|
| `/databridge/enable_control` | `std_srvs/SetBool`（**服务**） | 总使能 |
| `/databridge/enable_teleopt_device` | `protocol/srv/EnableTeleoptDevice` | 使能遥操作设备 |
| `/databridge/switch_teleopt_device` | `protocol/srv/SwitchTeleoptDevice` | 切换设备 |
| `/vr/meta_quest_control/trigger` | `std_srvs/SetBool` | 官方 App 的"开始接管"触发 |
| `/application/switch_sdk_controller_mode` | `protocol/srv/SwitchSdkControllerMode` | WebUI 切控制器模式 |
| `/realtime_controller_manager/switch_controller_mode` | `protocol/srv/SwitchControllerMode` | 底层模式切换 |

当前实测：`/vr_driver/start_control = false`、`/vr_driver/status = 1`。
`/databridge/enable_control` 作为**话题**时无发布者 —— 它是服务，被 WebUI 调用。

⚠️ **这些服务会真正使能机器人运动，未在受控环境下验证前不要调用。**

## 3. 相机（实测码率）

| 相机 | 话题 | 分辨率 | 帧率 | JPEG | 码率 |
|---|---|---|---|---|---|
| 头部 RGBD | `/camera_head_front/color/image_raw/compressed` | 1280×720 | 29.6 | 140 KB | 33.9 Mbps |
| 头部深度 | `/camera_head_front/depth/image_raw/compressedDepth` | — | — | — | — |
| 左臂/鸟瞰 | `/camera1/usb_cam1/image_raw/image_compressed` | 640×480 | 29.5 | 57 KB | 13.7 Mbps |
| 右臂/鸟瞰 | `/camera3/usb_cam3/image_raw/image_compressed` | 640×480 | 29.6 | 56 KB | 13.7 Mbps |

`/teleoperation/master/camera_status` 也印证：`head / left_hand / right_hand` 各一路，**没有头部双目**。

rosbridge 走 JSON 时 `uint8[]` 会被 base64 编码，线上膨胀约 33%（三路全开 ≈ 82 Mbps）；
用 `throttle_rate` + `queue_length:1` 可压到 ~31 Mbps（15fps）。

## 4. 待录制定标的未知项

用 `tools/vr_record.py` 在官方 Pico 遥操作运行时录 30 秒，即可确定：

1. `frame_id` 到底是什么（`world` / `odom` / `base_link`）
2. 位姿数值范围与缩放（手柄位移 → 末端位移的比例）
3. `_world` 与 `_related` 的差别（related 很可能是相对初始姿态，更适合 clutch）
4. `JoyTriggerState` 的字段与量程（夹爪）
5. `start_control` / `enable_*` 的调用顺序与时机

## 5. 工具

```bash
python tools/rosbridge_probe.py    # 列 524 个话题, 找相机
python tools/rosbridge_sniff.py    # 实测某话题的帧率/大小/带宽
python tools/rosbridge_types.py    # 查消息字段定义
python tools/rosbridge_listen.py   # 订阅若干话题打印首帧
python tools/rosapi_query.py nodes|who|node|params
python tools/vr_record.py          # 录制官方 VR 输入面 -> JSONL + 统计
```

## 6. 页面

| 页面 | 用途 |
|---|---|
| `cams.html` | 头部 + 两路手臂相机实时画面（纯 rosbridge，无 SDK） |
| `quest_vr_control.html` | WebXR → rosbridge 发布 `PoseStamped`；默认演练话题，勾选后发真实话题 |

两者都通过 `serve.py --no-tls --port 8080` 提供（**HTTP 即可**，因为 WS 到 9090 不经过 TLS，
WebXR 部分才需要 secure context）。

## 7. 视觉架构（已可离线验证）

### 模块划分

```
camera_stream.js          ← 与渲染方式解耦, 2D 页和 WebXR 页共用
├── RosBridgeClient       一条 WebSocket 复用所有话题, 断线指数退避重连
├── CameraStream          订阅 CompressedImage: base64 → ImageBitmap
│                         createImageBitmap 不可用时自动回退到 Image+objectURL
│                         解码跟不上直接丢帧(绝不排队), 保证永远是最新画面
└── MockCameraSource      canvas 合成 JPEG → toBlob → 解码 → 回调
                          走与真实流完全相同的解码/渲染路径
```

### 无机器人也能验证

```bash
# PC 本地就能跑
http://127.0.0.1:8080/cams.html?mock=1
```

无头 Chromium 实测结果（Edge 158，`--dump-dom` 抓取）：

```json
{"mock":true,"streams":[
  {"label":"头部 RGBD","frames":106,"fps":15,"dropped":0,"decodeErrors":0,"size":"1280x720"},
  {"label":"左臂 / 鸟瞰","frames":106,"fps":15,"dropped":0,"decodeErrors":0,"size":"640x480"},
  {"label":"右臂 / 鸟瞰","frames":106,"fps":15,"dropped":0,"decodeErrors":0,"size":"640x480"}]}
```

3 个 canvas 全部创建、各 15fps、零丢帧零解码错误。截图见 `docs/cams_mock.png`。

### 带宽与调参

| 参数 | 作用 |
|---|---|
| `?throttle=66` | 订阅节流(ms)，66≈15fps；带宽紧张时调大到 100–150 |
| `queue_length:1` | 只要最新帧，不做积压 |
| `?mock=1` | 本地合成，用于离线验证 |
| `?host=&port=` | 覆盖 rosbridge 地址 |

三路全开时：30fps 原始 ≈ 61 Mbps，JSON+base64 膨胀后 ≈ 82 Mbps；
throttle 到 15fps 且两路手臂降到 10fps，可压到 ≈ 25 Mbps。

### 尚未完成

- **WebXR 沉浸视图**：需要 secure context（`adb reverse` + localhost 或装 CA）；
  2D 页在 `http://` 下完全可用，VR 视图要等这一步解决。
- 真实流未验证（网段临时不可达），但解码路径已由 mock 覆盖。
- 头部是单目 RGBD，**没有真双目**；要立体感需 RGB+D 做 DIBR 合成。

## 8. 视觉页布局（数采优先的轻量 HUD）

```
┌──────────────────────────────────────────────────────────────┐
│ ┌────────┐        305 325 345[007]025 045 065      ┌────────┐ │ ← 航向带贴上沿
│ │ L-ARM  │                                          │ R-ARM  │ │
│ └────────┘                                          └────────┘ │
│  ● ARM        LOCKED                    ● ARM      LOCKED      │ ← 机械臂锁定状态
│                                                               │
│                        ─ ─                                    │
│                        ─ ─                                    │
│                    ────╫────  ← 地平线(随 pitch/roll)         │
│                        △                                      │
│                        ─ ─                                    │
│                                                               │
│            SPD 0.47   HDG 007   LIFT 0.51   PITCH +4.9        │ ← 单行关键数据
└──────────────────────────────────────────────────────────────┘
```

| 元素 | 映射 |
|---|---|
| 顶部航向带 + 数字框 | 头部 yaw |
| 中央地平线（pitch 平移 / roll 旋转）+ 端点短刻线 + ±10/±20 短刻 | 头部 pitch / 头显 roll |
| 中央小十字 | 固定基准 |
| 底部 SPD | 底盘线速度 |
| 底部 HDG | 方向 |
| 底部 LIFT | 腰部升程 |
| 底部 PITCH | 头部俯仰角 |
| PiP 下方状态条 | 机械臂解锁 / 锁定 |

**刻意去掉的**：坡度弧、俯仰梯数字、飞行路径标记、瞄准圈、底部多行数据块、
mock 水印。只保留"细白线 + 地平线 + 刻度带"这一层战斗机气质，其余让位给画面。

### 实现要点

- SVG，`viewBox` 跟随窗口，**1 单位 = 1 像素**，线宽 1.0–1.3px。
- 整层 `drop-shadow` 双层 + 页面暗角，保证真实明亮画面下细线可读。
- `defs/clipPath` 只在构造时建一次，resize 只更新 rect（修过重复 id 导致裁剪用旧几何的 bug）。
- ±10/±20 刻线必须挂在**地平线组内**，否则不会跟随 pitch/roll（已修）。

### 锁定状态数据源

`/teleoperation/slave/mode_controller_enabled_status`（`protocol/ModeControllerEnabledStatus`）。
字段名待机器人上线确认，当前代码对 `left_enabled / left / enabled` 做了兼容探测；
解析不到时保持 `UNKNOWN`（灰色），不会误报成已锁定。

### 已验证

- 1600×900 与 1280×1024 自适应（`docs/cams_hud.png`、`docs/cams_hud_43.png`）
- 无头 Chromium mock：3 路各 15fps、0 丢帧、`clipPath` 唯一、锁定条三态样式正确

## 9. 帧率上限与实测

### 源头与现状

| 环节 | 值 |
|---|---|
| 相机源头 | 头部 29.6 fps、两臂 29.5 fps（固定，改不了） |
| 之前默认 | 15 fps（`throttle_rate: 66ms`，保守设定） |
| 现在默认 | **头部 30 fps、两臂 12 fps** |

URL 可按相机覆盖：`?head=30&arm=12`，或统一 `?fps=20`；
`?adaptive=1` 会在解码占空比 >55% 时自动降频（只降不升，避免抖动）；
`?mockfps=30` 用于离线测渲染上限。

### 实测解码耗时（本机 CDP 真实计时，CPU 解码）

```
样本        JPEG     平均      p50      p95    理论上限
头部 720p   140 KB   3.33 ms  3.30 ms  3.60 ms   300 fps
手臂 480p    57 KB   1.39 ms  1.40 ms  1.60 ms   721 fps
```

结论：**解码不是瓶颈**。三路全开按 30fps 也只有约 20% 单核占空比。

### 真正的瓶颈排序

1. **网络带宽** —— 三路 30 fps ≈ 33.6 Mbps 原始，JSON+base64 后 ≈ **45 Mbps（仅头部）**，
   三路合计 ≈ 82 Mbps。降到 head 30 / arms 12 约 59 Mbps。
2. **机器人 rosbridge 的序列化 CPU** —— 每帧 140KB → base64 字符串，30fps 下是持续的 Python 开销。
3. **头显 CPU** —— Quest 的 XR2 Gen 2 单核约为本机的 1/4，720p 解码预计 13–16 ms/帧，
   30fps 时占空比 40–50%，仍可行但余量不大。
4. 页面渲染 —— 可忽略。

### 推荐配置

| 场景 | 参数 | 估计带宽 |
|---|---|---|
| 带宽充裕、追求流畅 | `?head=30&arm=12` | ~59 Mbps |
| 常规 | `?head=24&arm=10` | ~47 Mbps |
| 拥挤 Wi-Fi | `?head=15&arm=8` | ~29 Mbps |
| 只看画面不操作 | `?head=30&arm=6` | ~48 Mbps |

### 在头显上怎么量

1. 打开 `bench.html`，点「开始测试」——得到**头显自身**的解码耗时和理论上限
2. 打开 `cams.html`，看左下角状态行：`HEAD xx fps · dec x.x ms`
3. `dec` 超过 `1000/目标fps × 0.55` 就该降频，或开 `?adaptive=1` 让它自己降

### 若瓶颈是网络（大概率）

- **CBOR 替掉 JSON+base64**：rosbridge 支持 `compression: 'cbor'`，`uint8[]` 走二进制可省掉 33% 的 base64 膨胀（82 → ~62 Mbps）。需要在客户端实现最小 CBOR 解码。
- 或改走 WebRTC DataChannel / 原生 H.264 流，彻底绕开 rosbridge 的文本编码。
