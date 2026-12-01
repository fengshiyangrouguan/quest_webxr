# 控制路径（rosbridge 直连）

视觉代码已封存到 `vision_frozen/`。这里只记录控制。

> **末端位姿控制请看 [ENDPOSE.md](ENDPOSE.md)。**
> rosbridge 无法接管控制（`NOT_IN_TELEOPT_MODE`），末端控制走 SDK：
> `set_end_pose` 的真实语义、频率门槛、0.7mm 死区、伺服桥接 `robot/bridge/`
> 都在那边，本文以下内容只涉及 rosbridge 的**观测**能力。

## 1. 已打通的能力

| 能力 | 状态 | 证据 |
|---|---|---|
| 连接 rosbridge | ✅ | `ws://<robot>:9090` |
| 订阅已有话题 | ✅ | `/vr_driver/status` 3/3 命中 |
| 调用服务 | ✅ | `/rosapi/get_time` 正常返回 |
| **发布话题** | ✅ | 双连接测试 10/10 投递，报文结构正确 |

## 2. 两个必须记住的协议坑

1. **publish 前必须 advertise**
   ```json
   {"op":"advertise","id":"p1","topic":"...","type":"geometry_msgs/PoseStamped"}
   {"op":"publish","topic":"...","msg":{...}}
   ```
   roslib.js 会自动做，手写裸协议漏了就是静默丢弃。

2. **订阅只能对已存在的话题生效**
   订阅一个还没人发布的话题会被 rosbridge 静默丢弃（`/rosapi/subscribers` 里看不到）。
   对真实机器人话题没影响（它们本来就存在），自建测试话题要先 advertise。

## 3. 控制面拓扑

```
Quest 浏览器 --rosbridge--> /vr/cmd/{left,right,head}_pose_world  (PoseStamped)
                                        |
                                   /databridge  (控制中枢)
                                        |
                                  控制器 -> 电机
```

`/xr_vr_driver_ros_node` 的唯一职责就是把 Pico 头显位姿翻译成上面三个话题，
**换掉它不影响下游**。

### 相关话题

| 话题 | 类型 | 发布者 → 订阅者 |
|---|---|---|
| `/vr/cmd/left_pose_world` | `PoseStamped` | vr_driver → databridge |
| `/vr/cmd/right_pose_world` | `PoseStamped` | vr_driver → databridge |
| `/vr/cmd/head_pose_world` | `PoseStamped` | vr_driver → databridge |
| `/vr_driver/start_control` | `Bool` | vr_driver（当前 `false`） |
| `/vr_driver/status` | `UInt8` | vr_driver → databridge（当前 `1`） |
| `/left_arm/end_pose` | `PoseStamped` | 读当前末端位姿，`frame_id=left_arm_neutral` |
| `/right_arm/end_pose` | `PoseStamped` | `frame_id=right_arm_neutral` |
| `/teleoperation/slave/master_left_arm_pose_world` | `CustomPoseStamped` | teleoperation → databridge |

### 接管相关服务（请求字段已确认）

| 服务 | 请求 | 枚举 |
|---|---|---|
| `/whole_body_controller/set_control_mode` | `command: uint8` | START_CONTROL=1, STOP_CONTROL=2, START_RECOVERY=3, START_FOLDING=4, START_REASONING=5, START_FREE_DRAG=6 |
| `/realtime_controller_manager/switch_controller_mode` | `mode: uint8` | 响应 1=SUCCESS, 2=FAILED, 3=HARDWARE_DISABLED |
| `/databridge/enable_control` | `data: bool` (`std_srvs/SetBool`) | — |
| `/databridge/enable_teleopt_device` | `teleoperator_type: uint8`, `enable: bool` | 类型枚举未公开 |
| `/databridge/switch_teleopt_device` | `teleoperator_type: uint8` | 同上 |
| `/application/switch_sdk_controller_mode` | `control_type: uint8`, `control_mode: uint8` | 未公开 |
| `/switch_realtime_controller_mode` | `target_mode`, `request_for_homing`, `try_recover`, `target_motion_state`, `data_collection_mode` | 未公开 |
| `/vr/meta_quest_control/trigger` | `data: bool` | — |

⚠️ `teleoperator_type` / `target_mode` 的取值**没有常量定义**，只能通过观察官方
VR 接管时的状态变化反推。

## 4. 当前机器人状态

```
/vr_driver/start_control        = false    未接管
/vr_driver/status               = 1
/teleoperation/slave/mode_controller_enabled_status   不发布（未进遥操作）
/vr/cmd/*_pose_world            无数据
```

即：**现在发布 `/vr/cmd/*` 不会有任何动作**。这正好适合做"同位置零动作"测试。

## 5. 待解决的未知

1. `/vr/cmd/left_pose_world` 的 `world` 帧与 `/left_arm/end_pose` 的
   `left_arm_neutral` 帧之间是什么关系（平移+旋转常量？）
2. 位姿数值范围与手柄位移的缩放关系
3. `teleoperator_type` / `target_mode` 的正确取值
4. 接管的最小调用序列

**这些只能靠录一次官方 Pico 遥操作来标定**：`tools/vr_record.py` 会在官方遥操作运行时
把 VR 驱动的全部输出录成 JSONL 并统计帧号/坐标系/运动范围。

## 6. 工具

```bash
python tools/control_probe.py     # 控制面状态总览
python tools/srv_details.py       # 服务请求字段 + 枚举常量
python tools/pubsub_check.py      # 双连接发布/订阅验证
python tools/sub_check.py         # 对照实验(读取/订阅/发布分离)
python tools/peek.py              # 取任意话题首帧 JSON
python tools/vr_record.py         # 录官方 VR 输入面 (标定用)
```

## 7. 安全顺序

1. ~~协议验证~~（已完成，发布通道确认可用）
2. **同位置零动作测试**：把 `/left_arm/end_pose` 当前值原样发到
   `/vr/cmd/left_pose_world`，看是否被接受、`start_control` 是否变化
3. **录官方 VR 遥操作**标定帧关系与缩放
4. 小幅度单轴测试（±1cm，有人在旁、急停在手）
5. 才考虑完整接管

第 2 步之前需要确认：机器人是否已经处于可接管状态、急停是否在手边。

## 8. 真机测试结果 (2026-11-26, 机器人 192.168.31.179)

### 8.1 已验证通过

| 测试 | 结果 |
|---|---|
| 连接 rosbridge / 订阅已有话题 | ✅ |
| 调用服务 (`/rosapi/get_time`) | ✅ |
| 发布话题 (advertise + publish) | ✅ 双连接 10/10 投递 |
| 未接管时发 `/vr/cmd/left_pose_world` | ✅ **位移 0.0000 m**，无副作用 |
| `/vr/meta_quest_control/trigger {data:true}` | ✅ `success: true`，`start_control` False→True |
| 接管启用后发当前位姿 | ✅ **位移 0.0000 m**，说明 `world` 帧 == `base_link` |
| 接管启用后发 +2cm 并回位 | ❌ **位移 0.0000 m，完全没动** |

### 8.2 关键发现

**`/vr/meta_quest_control/trigger` 是 VR 驱动的接管开关**，但它只翻转
`/vr_driver/start_control`，**不会改变控制器模式**：

```
启用前后 /realtime_controller_manager/mode_controller_enabled_status 完全一致
  {"mode": 1, "ready": true, "motion_planner_status": 1}

/realtime_controller_servo_states
  joint_names: ["safety_controller_state", "lift_joint"]     ← 只有安全控制器和升降
  current_mode: 1
```

**手臂根本不在伺服模式**，所以 databridge 收下位姿但不执行。

### 8.3 还缺的一步

必须先把手臂切进伺服/遥操作模式，候选：

| 候选 | 说明 |
|---|---|
| `/databridge/enable_control` (SetBool) | 最可能就是"允许遥操作设备控制"的开关 |
| `/databridge/enable_teleopt_device` | 需要 `teleoperator_type`，取值未知（WebUI 里是字符串 `"vr"`，服务里是 uint8） |
| `/realtime_controller_manager/switch_controller_mode` | `mode: uint8`，取值未知 |
| `/switch_realtime_controller_mode` | `target_mode` 等 5 个字段，取值未知 |

这些枚举**没有常量定义**，WebUI bundle 里也没有调用点（切模式不是 WebUI 做的，
是机器人侧应用或主端做的）。

### 8.4 安全边界（已验证）

- 未接管时发布位姿：无副作用
- 启用 VR 驱动标志但不切控制器模式：仍然无运动
- 所以当前所有实验都不会让机械臂动 —— 这是好事，说明门控是分层的

## 9. 突破口: SDK 装在机器人上跑 (2026-11-26 16:10)

### 9.1 结论

**rosbridge 无法接管**：`/application/switch_sdk_controller_mode` 返回
`{"res": false, "error_reason": "No SDK task excuted!"}` —— 控制入口由 `sdk_server`
独占，必须先有 SDK 会话。而 `enable_teleopt_device` 始终报 `NOT_IN_TELEOPT_MODE`。

**改在机器人本机跑官方 SDK 后一切打通**：

```
Connected to robot model: quanta_x1
work_mode(SDK):       True
manip_mode(END_POSE): True
set_end_pose  ->  实际位移 0.0074 m   (RESULT: MOVED)
```

### 9.2 机器人信息

| 项 | 值 |
|---|---|
| model | `ex001`（SDK 自报 `quanta_x1`） |
| device_sn | `XREX21ZD2605060585` |
| hostname | `xr-msi-ex001-585` |
| 固件 | **v00.02.12.20** |
| SSH | `xr@192.168.40.10` / `123`（来自官方文档） |
| OS | Ubuntu 24.04, Python 3.12.3 |
| ROS | Jazzy，跑在 Docker 里（`ex001-*` 容器） |
| sdk_server | 监 50051 |

### 9.3 SDK 安装（在机器人上）

标准 `pip install x2robot-1.1.2` 会拉 `av`(35MB)+`opencv`(79MB)，容易超时。
控制用不上这两个，最小安装即可：

```bash
pip3 install --target /home/xr/x2sdk/lib112b -i https://pypi.tuna.tsinghua.edu.cn/simple \
     --no-deps https://github.com/X-Square-Robot/sdk_robot/releases/download/v1.1.2/x2robot-1.1.2-py3-none-any.whl
pip3 install --target /home/xr/x2sdk/lib112b -i https://pypi.tuna.tsinghua.edu.cn/simple \
     "betterproto2~=0.10.0" grpcio grpcio-tools protobuf numpy python-dateutil typing-extensions
```

运行：`PYTHONPATH=/home/xr/x2sdk/lib112b python3 script.py`

> SDK v2.0.0 **不可用**（`GetModelType` → UNIMPLEMENTED，服务端太旧）；
> v1.1.2 与固件 v00.02.12.20 实测可用（文档标称 v1.1.0/1.1.1 对应此固件）。

### 9.4 关键坐标系更正

`get_end_pose()` 返回 `frame_id = left_arm_neutral`（**不是** `base_link`）。
之前用 `/whole_body/left_arm/end_pose`（base_link 帧）去推是错的。
SDK 的 `set_end_pose` 与 `get_end_pose` 用的是同一套 `*_arm_neutral` 局部帧，闭环自洽。

### 9.5 最小可用序列

```python
from x2robot import connect
from x2robot.sdk import RobotModeParam, RobotWorkMode
from x2robot.sdk import ManipulatorControlMode, ManipulatorControlModeParam

r = connect("x2://127.0.0.1:50051")
r.system.set_work_mode(RobotModeParam(mode=RobotWorkMode.SDK))
r.robot_control.set_manipulator_control_mode(
    ManipulatorControlModeParam(mode=ManipulatorControlMode.MANIPULATOR_END_POSE))
r.left_arm.set_end_pose(pose)      # 50Hz 流式, 小步累加
```

### 9.6 最终架构

```
Quest 浏览器 (WebXR)
      │  WebSocket
      ▼
桥接进程 (跑在机器人上, Python + x2robot SDK)
      │  gRPC localhost:50051
      ▼
sdk_server → 控制器 → 电机
```

好处：绕开 Windows 装不了 SDK、绕开 rosbridge 无接管权、链路最短、延迟最低。

## 10. 事故与恢复记录 (2026-11-26 16:20)

### 10.1 现象

右臂根部关节 `j1` 转到 **1.549 rad ≈ 88.7°** 并锁死（j5=-1.402, j6=0.989），
机器人拒绝一切运动指令（`homing` / `recover_emergency_stop` 均返回 `status: 2`）。

### 10.2 根因

```
/application/error_codes:
  error_code=262423  level=3  exception="PositionTrackingLost"
  frame_id="ex001_safety_controller"
/realtime_controller_servo_states: error_codes=[7, 0]
```

**安全控制器判定"位置跟踪丢失"** —— 指令目标与实际位置偏差超出容差，
安全控制器锁死全部运动。这是保护动作，不是机械故障。

### 10.3 为什么会转到 90°

所有运动指令都是 `--arm left`（左臂），右臂从未被直接命令。最可能的原因组合：

1. **`set_manipulator_control_mode` 是整机级的**（官方文档明确：不能单独设左右臂），
   进入 `END_POSE` 模式时**双臂同时被纳入伺服**。
2. 我们的 rosbridge 实验进入过 `CONTROLLER_MODE_ENDPOSE_TELEOP(13)`，
   该模式下 databridge 会驱动双臂；而 `/vr/cmd/right_pose_world` 从未发布过数据，
   右臂拿到的是默认/无效目标 → 大幅运动 → 跟踪误差超限 → 安全控制器锁死。
3. 零位是接近奇异的位形，笛卡尔小位移可能对应很大的关节角变化。

### 10.4 恢复步骤（已验证）

```text
1. /safety_controller/reset                    (std_srvs/Trigger)  -> success
2. /realtime_controller_manager/recover_exception (std_srvs/Trigger) -> 清除故障
3. robot_control.homing()                      -> 双臂回零（返回可能报 planner error 但动作已执行）
4. /realtime_controller_manager/switch_controller_mode(1)  -> 回到 IDLE
```

复位后状态：`error_codes: []`，`servo error_codes: [0,0]`，双臂 joints ≈ 0。

### 10.5 下次必须遵守

| # | 规则 | 原因 |
|---|---|---|
| 1 | 进入 END_POSE / teleop 模式后，**先对双臂同时以当前位姿流式保持 ≥1s**，再动任何一只 | 防止未命令的那只臂被默认目标带走 |
| 2 | **不要从零位开始笛卡尔微动** | 零位接近奇异，小位移可能引发大关节角 |
| 3 | 每次只改一个自由度，幅度 ≤2°，逐次验证 | 便于定位问题且可控 |
| 4 | 运动前后都记录两侧关节角，差值超阈值立即回停 | 及早发现异常 |
| 5 | 一旦出现 `PositionTrackingLost`，按 10.4 恢复，不要反复试运动 | 故障态下所有运动指令都会被拒 |
