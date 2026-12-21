# 自变量 Quanta X1 Pro · VR 遥操作项目总结

> 记录时间：2026-11-26。所有结论均附实测数据，未验证的推测已明确标注。

---

## 1. 目标与现状

**目标**：用 Meta Quest（WebXR）遥操作 Quanta X1 Pro 双臂机器人，替代官方 Pico 4 Ultra 方案。

**架构（最终形态）**

```
Quest 浏览器 (xr.html)
    │  wss  (JSON 行: grab / delta / gripper / head / lift / chassis / wrist / reset)
    ▼
PC: serve.py  :8080   HTTPS + WebSocket + 静态页
    │  原样转发 / 接收机器人状态
    ▼
机器人: robot.bridge  :9200
    │  gRPC localhost:50051 (x2robot SDK v1.1.2)
    ▼
机械臂 / 夹爪 / 升降台 / 头部 / 底盘 / 头部相机
```

**为什么这样分层**：浏览器不能开裸 TCP；桥接必须在机器人本机跑（gRPC 走 localhost 才能达到 500Hz）；PC 只做协议转接。

---

## 2. 硬件与运行环境

| 项 | 值 |
|---|---|
| 型号 | `ex001` / Quanta X1 Pro |
| SN | `XREX21ZD2605060585` |
| 主机名 | `xr-msi-ex001-585` |
| 固件 | `v00.02.12.20` |
| OS | Ubuntu 24.04 / Python 3.12.3 |
| 网络（本次） | 机器人 `192.168.40.10`，PC `192.168.40.8`（WLAN） |
| SSH 凭据 | `ssh xr@<robot>` / 密码 `123` |
| RustDesk | 密码 `X2robot.com` |
| WebUI | `http://192.168.40.10/` |

**SDK 关键约束**

- `x2robot` **v2.0.0 连不上**（`GetModelType ... UNIMPLEMENTED`）；**v1.1.2 可用**
- 官方 wheel 只有 `manylinux`，**Windows 上装不了** → 所有控制代码必须在机器人本机跑
- 安装位置 `/home/xr/x2sdk/lib112b`，用法 `PYTHONPATH=/home/xr/x2sdk/lib112b python3 ...`
- 机器人系统 Python 有 **PIL 10.2.0**，SDK 路径下另有 **numpy 2.5.5**；无 cv2

---

## 3. SDK 接口实测清单

### 3.1 机械臂

| 接口 | 语义 | 实测要点 |
|---|---|---|
| `arm.set_end_pose(Pose)` | 末端位姿 | **绝对目标 + 控制器内部插值**，见 §4 |
| `arm.get_end_pose()` | 当前位姿 | `frame_id = left_arm_neutral` / `right_arm_neutral`（**不是** base_link） |
| `arm.set_joint_positions(JointPositions)` | 关节角 | **"直接过去"**，无插值，见 §5 |
| `arm.get_joint_states()` | 关节状态 | 含 `*_gripper` 关节 |
| `robot_control.set_manipulator_control_mode(...)` | 模式切换 | **整机生效**，不能按臂单独设置 |

关节限位（文档）：`lower=[-2.792, 0.0, -3.14, -1.57, -1.4, -1.745]`，`upper=[2.792, 3.44, 3.14, 1.57, 1.4, 1.745]`

### 3.2 外围子系统

| 子系统 | 接口 | 单位 / 范围（实测） |
|---|---|---|
| 夹爪 | `left_gripper.set_position(GripperPosition(position))` | 0 ~ **1.5**（文档写 4.5，实际下发 3.0 只到 1.51）；**绝对目标，单次即生效** |
| 升降台 | `lift.set_lift_position(LiftPosition(position))` | 0 ~ 0.78 m |
| 头部 | `head.set_pose(HeadPose(pitch, yaw))` | **弧度**（文档写 degrees，是错的）。X1 限位 pitch `[-0.06, 0.90]`、yaw `[-1.20, 1.20]`；下发限位再收至 **±1.12**（顶到极限时电机有异响） |
| 底盘 | `chassis.set_control_mode(VELOCITY)` + `set_velocity(ChassisVelocity)` | `vel_x` m/s、`vel_y` 未使用、`vel_yaw` rad/s |
| 头部相机 | `head_camera.get_rgb_image()` | 返回 `CompressedImage(format='jpeg')`，1280×720，约 113~135 KB，可达 30 fps |
| 视频传输 | `bridge/h264.py`（GStreamer） | SDK 只给 JPEG；机器人端用 `vah264enc`（硬编，`x264enc` 兜底）转 H.264 fMP4，浏览器 MSE 播放。头部 **1280×720**（原生），左右 640×480；约 0.1~4 Mbps/路 |
| 左/右臂相机 | `left_arm_camera.get_raw_image()` / `right_arm_camera.get_raw_image()` | 640×480 jpeg，约 45~49 KB。**没有 `get_rgb_image`**；`get_elbow_image()` 返回 `camera not available`（本机没装肘部相机） |
| 回零（官方） | `robot_control.homing()` | `Homing the robot, all joints will be homing to the home position` → `/xr.sdk.RobotControl/Homing`；单臂可用 `left_arm.reset()` / `right_arm.reset()`（`Reset arm to home position`） |
| 急停（官方） | `robot_control.emergency_stop()` / `recover_emergency_stop()` | 只在必要时调用 |
| 数采流（官方） | `action_data_collection.get_vr_*_stream()` | `get_vr_head_pose` / `get_vr_left_arm_pose` / `get_vr_left_gripper_joint_state` / `get_vr_right_arm_pose` / `get_vr_right_gripper_joint_state`。**只在官方 Pico 遥操作时有数据**；Quest 链路实测五路全空 |
| 数采录包（官方） | `/bag_recorder/recorder_act`（rosbridge :9090） | `START_RECORD=1` / `STOP_RECORD=3`，`task_type=0`、`bag_process_mode=1`；订阅全部关节/末端/夹爪/相机/深度/音频；输出 `bags_local/<bag>.tar`（zstd MCAP），3s≈33MB |

`HeadPose` 传角度会返回 `"Head pose is not valid"`；传弧度才接受。头部是伺服目标，**变化后连发 0.6s 更稳**。

---

## 4. `set_end_pose` 的真实语义（核心标定）

**是"绝对目标位姿 + 控制器内部插值"，必须持续刷新。**

| 实验 | 结果 |
|---|---|
| 只发 1 次 +20mm | 走 0.71mm 后停住 |
| 30Hz × 85 帧 | 走 2.4mm |
| 300Hz × 210 帧 | 走 7.32 / 8mm |
| 500Hz × 0.7s，+30mm | 0.3s 内到 29.44mm（98%） |

**频率门槛（+10mm 目标，只改频率）**

```
 20 Hz : 50%     100 Hz : 85%     300 Hz : 90%
 50 Hz : 80%     200 Hz : 88%     500 Hz : 93%
```

是**软饱和**，不是开关。官方示例 `dt=0.002`（500Hz）就是设计点。**选 500Hz。**

> 早期曾误判为"需要 2000Hz"，原因是测试脚本进 END_POSE 后没预热就直接下发。

**到位死区 = 0.7mm（决定性）**

| 目标 | 到达 | 差值 |
|---|---|---|
| 30 mm | 29.44 | 0.56 |
| 10 mm | 9.26 | 0.74 |
| 8 mm | 7.30 | 0.70 |

恒定 → 是**死区**，不是增益不足。推论：**目标若只领先实测 0.2~0.3mm，控制器判定已到位，完全不动。** 这正是早期"速度积分方案"失败的原因。

**速度能力**：加速约 140ms 到峰值 200 mm/s，30mm 用时约 0.3s。

**调用开销（频率预算）**

```
set_end_pose ×1     485 µs  → 2062 Hz
set_end_pose ×2     1001 µs →  999 Hz
get_end_pose         378 µs
写2 + 读2           1817 µs →  550 Hz   ← 单线程塞不进 500Hz
```

→ **伺服线程只写（500Hz，48% 占用），读数交给独立线程（100Hz）**。gRPC 调用会释放 GIL。

---

## 5. 关节模式：必须自己插值

`set_joint_positions` 是**直接过去**的，没有任何速度限制。一次性下发大角度差 = 全速甩过去。

```python
# 错：走一步等一步 → 一卡一卡（13 次顿挫）
set_joint_positions(step); wait_until_arrived(); next_step()

# 对：50Hz 连续插值 + smoothstep 缓入缓出（192 帧平滑）
a = 0.5 - 0.5*cos(pi * t/T)
set_joint_positions(start + a*(target-start)); sleep(1/50)
```

实测：1 rad 位移、峰值 0.3 rad/s、192 帧，最大跟随误差 0.031 rad，残差 0.013 rad。
**时长规划**：`T = (π/2) * 最大位移 / 峰值速度`（smoothstep 峰值速度 = π/2 × 平均）。

---

## 6. 坐标系（已用 TF 验证，非推测）

`base_link` 与 `chassis_base_link` 同朝向。由 TF 铁证：

```
chassis_base_link -> left_wheel_link  t=(0, +0.240, 0.086)   左轮在 +Y → Y=左
chassis_base_link -> left_tof_link    t=(+0.284, 0.102, 0.175) 前 TOF 在 +X → X=前
chassis_base_link -> 2d_laser_link    t=(+0.235, 0, 0.219)    激光在上 → Z=上
```

所以 **机器人系：X=前、Y=左、Z=上**。WebXR 参考系是 `x=右, y=上, z=后`，映射为：

```js
robot_x = -dp.z    robot_y = -dp.x    robot_z = dp.y
```

**已用真实运动验证**：页面发 `cmdVec=[148.7, -5.8, 19.1]`，机械臂实际位移 `ΔX=+83.3, ΔY=-1.4, ΔZ=+25.9 mm`。方向正确。

`?yaw=<度>` 可绕竖直轴旋转，用于适配操作者站位朝向；本次实测 `yaw=0` 即正确（操作者与机器人同向）。

---

## 7. 事故记录（**重要更正**）

### 2026-11-26 左臂突然下垂

**当时的错误结论**：以为机器人"突然掉电"，并据此写了一整套"掉电保护"规则。

**真实原因（事后复盘确认）**：我下发了 **0.997 rad（57°）的关节指令**，且用的是 `set_joint_positions` —— 该接口**直接过去、无插值、无速度限制**，机械臂以全速甩了过去。

**次生现象**：j2 的编码器读数绕过 −2π（`-6.2028 ≈ 0.0806 − 2π`），安全控制器按原始读数判定越限，锁死为 `PosLimitUnrecoverable`。

**已被证明无效的恢复手段**（勿重复）：

| 调用 | 返回 | 结果 |
|---|---|---|
| `/safety_controller/reset` | success | 故障码不变 |
| `/safety_controller/init` | success | 故障码不变 |
| `/realtime_controller_manager/recover_exception` | success | → `PosLimitUnrecoverable` |
| `/application/recover_exception` | `res:true, code:0` | 故障码不变 |
| `/socketcan_bridge/recover_can` | "No CAN interface needs recovery" | 不是总线陈旧帧 |
| `switch_controller_mode(1)` | `{"status": 2}` FAILED | 切不动 |

**最终恢复方式**：官方 WebUI 回零。

**另一件同类事故**：复位机械臂时页面仍在发 `delta`，复位一结束伺服恢复就立刻执行了页面的目标，左臂被带走到 `[0.168, 1.533, ...]`。**复位前必须先断开 relay。**

### 由此确立的规则

1. **关节模式的目标要自己插值**，绝不一次性下发大角度差。
2. **任何脚本必须先声明会不会写**。`set_work_mode` / `set_manipulator_control_mode` / `set_control_mode` 都是写操作，哪怕"只是切模式"也会改变机械臂受力状态。
3. **复位/恢复前先断开客户端**。
4. 坠落或异常后**不要直接做笛卡尔运动**，先关节空间回安全位形。
5. 编码器出现 `x − 2πn` 形式的越限值时，机械可能完全正常，需要重新回零。

**安全位形（本次最终采用）**：`[0.0, 0.90, -0.38, 0.0, 0.0, 0.0]`
零位 `[0,0,0,0,0,0]` 是**病态位形**（j1 曾为 18mm 位移摆动 0.215 rad），不可用于笛卡尔运动。

---

## 8. 控制演进史（三代方案）

| 代 | 方案 | 结果 |
|---|---|---|
| 一代 | 速度式：`target = measured + v*dt` | **失败**，只有 1mm/s。目标只领先实测 0.2~0.3mm，掉进 0.7mm 死区 |
| 二代 | 速度积分：`aim += v*dt` | **可用**但手感差："微微歪一点就一直在累积走"。因为速率式，手停不下来 |
| 三代 | **位置式：`target = 抓取基准 + 手部增量`** | 当前方案。手停哪末端停哪，速度由控制器自己规划 |

**三代是最终方向**，因为它贴合 `set_end_pose` 的原生语义（绝对目标 + 内部插值），不再叠一层积分。

---

## 9. `robot/bridge/`（伺服桥接，机器人本机）

### 线程模型

| 线程 | 频率 | 职责 |
|---|---|---|
| `servo_loop` | 500 Hz | 双臂 `set_end_pose`；复位期间跳过 |
| `reader_loop` | 100 Hz | 读双臂位姿 + 关节状态 |
| `aux_loop` | 20 Hz | 升降；每 0.5s 回读夹爪/头/升降实际值（被回读拖到 ~12Hz） |
| `head_loop` | 50 Hz | 头部 `set_pose`（单独线程；原先挤在 20Hz aux 里，转头一顿一顿） |
| `chassis_loop` | 30 Hz | 底盘 `set_velocity` 定频重发（单独线程；间隔必须均匀） |
| `grip_loop` | 30 Hz | 夹爪目标按 `GRIP_RATE` 限速逼近（单独线程） |
| `cam_loop` | 30 fps | 三路相机取流 → H.264/fMP4 编码 → 广播（每路一个线程） |
| `tcp_source` | — | 接收指令 + 广播状态 |

### 位置模式

```python
# 抓取时记录基准
grab[side] = 当前末端位姿;  dp = 0
# 每周期
target = grab[0:3] + dp
target_q = q_mul(grab[3:7], dq)
# 未抓取时 target = 实测（保持，不回基准）
```

### 指令协议（JSON 行，TCP :9200）

```json
{"type":"grab","side":"left"}                       // 记录基准
{"type":"delta","left":{"dp":[x,y,z],"dq":[qx,qy,qz,qw]}}  // 相对基准
{"type":"release","side":"left"}                    // 保持当前位置
{"type":"gripper","left":0.8,"right":0.0}           // 0..1.5
{"type":"head","pitch":0.3,"yaw":0.5}               // 弧度
{"type":"lift","pos":0.70}                          // 0..0.78 m
{"type":"chassis","vx":0.05,"vyaw":0.0}             // 0.4s 超时归零
{"type":"wrist","left":0.02,"right":0.0}            // 腕部精准增量 rad (需 arm_lock + 对应 grab)
{"type":"reset"}                                    // 双臂 → 安全位形
```

### 安全机制

| 机制 | 说明 |
|---|---|
| 看门狗 | 0.3s 无输入手臂速度归零；底盘 0.4s 超时归零 |
| 目标夹紧 | `--maxdev` / `--maxdev-r`，**默认 0 = 关闭** |
| 夹爪限速 | 目标按 `GRIP_RATE`（默认 3.0 单位/秒）逼近，不再一跳到底；`--grip-rate` 可调，0=关闭 |
| 目标瞬移检测 | 单周期跳变 >5mm 记录（用于定位跟踪跳变） |
| `set_end_pose` 返回码 | 累计失败 >2000 次中止 |
| 复位 | 50Hz smoothstep 插值到 `SAFE_JOINTS`，峰值 **0.6 rad/s**（最短 0.3s） |

**关于夹紧**：夹住位置目标后姿态仍在积分，逆解只能靠扭转腕关节去凑 —— 实测导致腕关节乱转。所以默认**关闭**，只在调试时显式开启。

---

## 10. WebXR 层（`xr.html`）

### 输入映射（对齐 `nova_quest_input_mapping_grip_deadman_trigger_gripper_v1`）

| 输入 | 功能 |
|---|---|
| **握持 Grip** | **按住 = 解锁**（机械臂跟手）；**松开 = 锁定**（机械臂原地锁住）。只管机械臂 |
| **扳机 Trigger** | 夹爪 0..1 → 0..1.5；**只在锁定（松开握持）时可操作**，解锁期间一个指令都不发；重新锁定后要再动一下扳机才接管 |
| **左摇杆** | 底盘：Y 前进、X 转向（精准控制模式关闭时**随时可用，不绑 deadman**，死区 0.25） |
| **右摇杆 Y** | 升降台，0.12 m/s 积分（精准控制模式关闭时**随时可用，不绑 deadman**） |
| **左/右摇杆 X**（精准控制模式） | 腕部锁死时：左/右腕 j6 微调（绕工具 z 轴偏移，`WRIST_RATE=0.5 rad/s`，限幅 ±1.2 rad）；接管态按住握持才生效；此时底盘、升降台、手柄头部摇杆暂停 |
| **头显朝向** | 头部 yaw/pitch，弧度，按 X1 限位夹紧 |
| **长按 X** | 接管：zero → safe（进入接管态；头部左右回正） |
| **短按 X**（接管/暂停态） | 暂停 / 恢复（暂停时离合无效） |
| **长按 X**（接管/暂停态） | 复位零位（reset）+ 退出接管；回零完成后头部左右回中（yaw=0） |
| **长按 A+B** | to_safe（回安全位形；保持接管态，不碰头部；离合按住时忽略） |
| **长按 A / 长按 B** | 录制开始结束 / 丢弃本轮录制 |

> **Quest 手柄按钮索引（踩过的坑）**：`xr-standard` 里扳机/握持应该在 `buttons[0]`/`buttons[1]`，
> 但这台 Quest 上报 12~13 个按钮，两者还会**逐帧出现在两套位置**（0/1 与 7/8），
> 只认一套会让读数在 0 和 1 之间跳 —— 表现是"夹爪在 0 和 1.5 之间乱甩 / 完全没反应"。
> 现在对两套都取 max：握持 `max(1,7)`、扳机 `max(0,8)`；若捏握持时动的是夹爪，
> 用 `?btn=swap` 换成握持 `max(0,8)`、扳机 `max(1,7)`。

依据：`quest_input_handoff/.../quest_input_mapping.py` 的 schema 名
`nova_quest_input_mapping_grip_deadman_trigger_gripper_v1`，以及 openarmx 官方文档"握把扳机=使能 / 食指扳机=夹爪控制"。

### WebXR API 陷阱（全部踩过并修复）

| 陷阱 | 症状 | 修复 |
|---|---|---|
| `optionalFeatures` 里请求 `"layers"` | `"Can't use baseLayer with layers feature requested"`，渲染循环一次都不跑 | **不要请求 layers**，用 `XRWebGLLayer` |
| `layer.getProjectionMatrix(view)` | `is not a function`，`gl.clear` 后立刻抛 | 改用 `view.projectionMatrix` |
| 双眼共用全屏视口 | 左眼画面跑到右边、两眼分太开合不上 | **每眼 `layer.getViewport(view)`** |
| `UNPACK_FLIP_Y_WEBGL` 用错/未复位 | **HUD 上下颠倒**（相机上传后污染后续画布上传）；或 **头部相机画面上下颠倒** | 这个 quad 的 uv 本来就是 `v=0` 在上，相机纹理**不要再 flip**；每次上传后复位 `false` |
| `xr-standard` 索引搞错 | 扳机/握持读不到（读成了摇杆 X/Y） | 扳机 `buttons[0]`、握持 `buttons[1]`、摇杆 `axes[2..3]` |
| 裸手追踪误吸合 | 放下手柄后手臂跟随漂移 | **`USE_HANDS: false`**，跳过 `src.hand` 输入源 |
| 摇杆死区太小 | 松手后残余噪声持续发速度 | 死区 0.15 + 重新归一化；摇杆走 deadman |
| 限速写成限制绝对角度 | **腕部被锁死在 2°** | 改为限制**每帧增量** |

### 位置式控制的抗跳变措施

```js
// 1. 断帧保护: 会话暂停/唤醒时平移抓取基准, 让 dp 保持不变
if (gap > 120ms) { st.p0 += handNow - handPrev; }

// 2. 低通: 滤掉跟踪噪声（否则腕关节发出卡顿声）
SMOOTH = 0.35

// 3. 限速: 限制每帧增量, 跟踪跳变最多让目标以 MAX_RATE 追赶
MAX_RATE = 0.8 m/s, MAX_WRATE = 3.0 rad/s
```

### 验证手段

页面内置 **diag 每秒回传**，通过 relay 打印到 PC：

```
[diag] v=<构建号> inXR= step= ref= frames= got= cam={rx,ok,drop,ready,err}
```

`step` 是 XR 初始化打点（`requestSession → glContext → makeXRCompatible → initGl → xrWebGLLayer → refSpace → raf → done`），失败时 `ERR=enterVR@<步>: <原始错误>`。

**服务端注入构建号 + 页面每 3s 查 `/version`**，发现新版自动重载 —— 否则永远在跑旧代码。

---

## 11. 头部相机链路

```
机器人 get_rgb_image()  JPEG 113KB @30fps (27 Mbps, Wi-Fi 撑不住)
    ↓ PIL 降采样 480 宽 + q55
9.8 KB/帧 @8fps ≈ 0.6 Mbps
    ↓ {"type":"frame","jpeg":"<base64>"}
PC relay 原样转发
    ↓ wss
Quest: atob → Uint8Array → createImageBitmap → texImage2D
```

**已实测**：机器人端 8.3 fps、9.8 KB/帧；relay 的 WebSocket 侧收到 8.1 fps / 683 KB / 5s。
**首帧内容验证**：能看到地面、站着的人、机器人自己的手臂。

**未解决 → 已修复（2026-11-26）**

`cam={'ready':True, 'ok':704}` 说明纹理上传成功，但头显里看不到画面。**不是**"绘制/放置层"问题，
根因是 `render()` 里多了一次"关掉 BLEND"的 HUD 重绘：

```js
gl.enable(gl.BLEND);  gl.drawArrays(...);   // HUD 正常混合
gl.disable(gl.BLEND); gl.enable(gl.DEPTH_TEST);
gl.drawArrays(...);                        // ← 同一个 HUD quad 又画一遍, 不混合
```

HUD 画布 `clearRect` 之后是 **RGBA=0**（透明）。关掉混合再画，透明区域被当成**纯黑**原样写进
帧缓冲，于是相机画面被整块盖掉，只剩白色 HUD 线 —— 表现就是"纹理成功了但画面不见"。

第二个缺陷：相机面板在 1.08m、HUD 在 1.00m，两者尺寸相同，相机在屏幕上比 HUD **小 7.4%**，
航向带和升降条会飘到画面外；而且那次"把相机画在最上层"的重绘在深度测试下永远被拒
（1.08 比 1.00 远）。

修法：删掉重复重绘；两层面板共用 `panelMatrix()` 一个矩阵；顺序固定为
**相机（不透明、写深度）→ HUD（混合、关深度测试）**。

**复现手段**：`tests/xr_cam_repro.py` 用假 WebXR 设备驱动**真实 `render()`**（不改渲染逻辑），
假机器人按 8Hz 推 JPEG，`gl.readPixels` 直接读回像素。修复前整块面板全黑
（`docs/hud_cam_black.png`），修复后见 `docs/hud_final.png`。


---

## 12. HUD

视觉语言对齐 `vision_frozen/hud.js` + `cams.html`：**1~1.3px 细线、白墨 0.88 / 辅助 0.42、
绿 `#3fb950` 锁定 / 琥珀 `#d29922` 未锁**，画布自带暗角（等价 `cams.html` 的 `#vignette`）
+ 暗投影保证亮画面下可读。canvas 1152×648（16:9），**无背景**，混合叠加在相机画面上，
跟随头部；与相机共用一个矩阵，像素级对齐。

| 元素 | 位置 | 数据 |
|---|---|---|
| 航向带（±60°，刻度朝上，当前值在开口方框内） | 顶部居中 | 头部 yaw |
| 地平线（中缝 + 端点下垂刻 + ±10/±20 极短刻）+ 四段小十字 | 中央 | 头部 pitch |
| 左/右相机小窗（真实视频） | 左上 / 右上（270×152 画布像素） | 独立 3D quad @30fps；HUD 只画边框/`左`/`右`，并用 `clearRect` 清掉暗角 |
| `L-ARM/左臂` 文字块：`末端` XYZ mm、`夹爪` 10 格、`● 解锁/锁定`（加粗：绿=解锁跟随中 / 琥珀=锁定原地） | 左上（小窗下方） | 双臂各自 |
| 同上 | 右上（小窗下方） | 双臂各自 |
| 升降台竖轴（刻度 + 游标 + 描边数字框，**框内不铺底色**） | 左侧偏中心 | 升降台位置 |
| 底部四组「标签 / 数值 / 单位」三段居中 | 底部 | 位移 / 底盘 / 伺服 / 俯仰 |
| 状态行 | 最下 | 接管中/已暂停/待机 · 链路 Hz · 在线 · 长按X 接管 |

双臂块**只有文字**，不加底板、不加边框 —— 与其余 HUD 符号保持同一层。
夹爪读数取**机器人实际反馈**（`aux_actual`），不是下发值；末端坐标取桥接下发的绝对目标 `aim`。

---

## 13. 工具清单（`tools/`）

| 工具 | 用途 |
|---|---|
| `put.py` | SFTP 上传 + md5 校验 + 语法检查 |
| `ssh_run.py` | 远程执行（`--cmd` / `--script`，后者用 `bash -s` 避引号问题） |
| `tcp_status.py` | 直连 :9200 只读状态（不干扰运行中的桥接） |
| `aux_test.py` | 夹爪/头部/升降/底盘/复位逐项验证 |
| `cam_ws_check.py` | 只读：数 WebSocket 侧的相机帧 |
| `joint_read.py` | 只读：读双臂关节角 |
| `tf_pose.py` | 只读：读 TF 树、算坐标系变换 |
| `peek.py` | 只读：取任意 ROS 话题首条消息 |
| `rosapi_query.py` | 只读：查节点/话题的发布者与订阅者 |
| `rosbridge_probe.py` | 列出机器人全部 ROS 话题（重点找相机） |
| `rosbridge_sniff.py` | 实测话题帧率/压缩大小/带宽 |
| `rosbridge_types.py` | 查消息类型字段定义 |
| `rosbridge_listen.py` | 订阅若干话题打印首条消息（截断） |
| `svc_list.py` / `srv_details.py` | 只读：列服务 / 查服务请求响应字段 |
| `cdp_bench.py` / `cdp_shot.py` / `cdp_eval.py` | CDP 浏览器自动化（解码基准 / 截图 / 执行表达式） |
| `xr_page_test.py` | 用 CDP 打开 `xr.html` 跑自动化测试，**内置真机安全闸门** |
| `vr_record.py` | 录制官方 Pico 遥操作的输入面（标定用） |
| `bag_act.py` | 官方 `/recorder` 录包：start/stop/inventory（rosbridge :9090） |
| `dc_probe.py` | 只读探测 `action_data_collection` 五路 VR 流（官方 Pico 才非空） |
| `ros_topics.json` | 机器人话题清单快照（数据） |

**安全闸门**：`xr_page_test.py` 会先读 relay 的 `/stats`，`tcp_target` 不是本地地址就拒绝运行 —— 因为它会发 `grab/delta`，曾经真的驱动过真机两次。

部署到机器人：把整个 `robot/` + `scripts/` 目录放到 `/home/xr/quest_webxr/`，用
`python3 -m robot.bridge.main` 启动（见 §15）。

---

## 14. 待解决

1. ~~**相机画面在 VR 里看不到**~~ —— 已修复，根因是重复的"不混合"重绘（§11）。
2. ~~**HUD 排版未在头显验证**~~ —— 已按 `vision_frozen/hud.js` / `cams.html` 重排，待头显复核。
3. **夹爪方向未确认** —— 当前 `不扣扳机=张开`，若相反改 `GRIP_INVERT`。
4. **头部相机画面朝下** —— 相机安装朝下，或需抬头（pitch 上限 0.90 rad）。
5. **`ENDPOSE.md` 已被本文取代** —— 旧文档中"掉电"结论是错的，请勿再引用。
6. **视频延迟（TODO：MSE → WebRTC）** —— 分片已减到 50ms，浏览器播放策略收紧
   （`LIVE_RESYNC 0.5→0.18`、`LIVE_LAG 0.10`、100ms 兜底），稳态约 0.18~0.2s；
   要 ~0.12~0.15s 需换 WebRTC（机器人侧去 `mp4mux`、逐帧 AU、PC 分发），
   详见 `HANDOVER.md` §9 待办 11。

---

## 15. 运行方式

```bash
# 机器人
cd /home/xr/quest_webxr
PYTHONPATH=/home/xr/x2sdk/lib112b python3 -m robot.bridge.main \
    --tcp 9200 --run-sec 1200 --status-hz 1
    # 可选: --no-cam 关相机(省0.6Mbps)  --maxdev 0.08 限位移

# PC
python relay/serve.py --port 8080 --tcp-target 192.168.40.10:9200

# 头显
https://192.168.40.8:8080/xr
```

**首次连接需要接受自签证书**（高级 → 继续前往）。请直接用 `https://`（服务只监听 TLS，`http://` 会握手失败）。

**注意**：桥接退出时会把机械臂留在 END_POSE 模式；复位前务必先断开 relay。
