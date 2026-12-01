# 末端位姿控制（SDK 路径）

rosbridge 无法接管控制（`/databridge/enable_teleopt_device` → `error_code=2 NOT_IN_TELEOPT_MODE`，
控制入口被 `sdk_server` 独占），所以末端控制走 SDK。本文记录 `set_end_pose` 的**真实语义**
（实测标定，非文档推测）和基于它的伺服桥接。

- 机器人：`ex001` / Quanta X1 Pro，固件 `v00.02.12.20`
- SDK：`x2robot` **v1.1.2**（v2.0.0 连不上，`GetModelType UNIMPLEMENTED`）
- 位置：机器人 `/home/xr/x2sdk/lib112b`，用法 `PYTHONPATH=/home/xr/x2sdk/lib112b python3 ...`

---

## 1. `set_end_pose` 是什么

**是"绝对目标位姿 + 控制器内部插值"，不是纯伺服参考，也不是一次到位的目标点。**

三条实测证据：

| 实验 | 结果 | 说明 |
|---|---|---|
| 只发 1 次 +20mm | 走 0.71mm 后停住 | 单发只活了极短窗口 |
| 30Hz × 85 帧（2.8s） | 走 2.4mm | 30Hz 低于门槛，插值窗口反复中断 |
| 300Hz × 210 帧（0.7s） | 走 7.32 / 8mm | 门槛以上，正常执行 |
| 500Hz × 0.7s，+30mm | 0.3s 内到 29.44mm | 98%，速度剖线完整 |

**所以：目标是绝对的，但必须持续刷新，否则控制器认为指令已过期。**

### 频率门槛（关键数据）

同样 +10mm 目标，只改变下发频率：

```
 20 Hz :  50%  ( 5.00 mm)
 50 Hz :  80%  ( 7.96 mm)
100 Hz :  85%  ( 8.53 mm)
150 Hz :  86%  ( 8.58 mm)
200 Hz :  88%  ( 8.76 mm)
300 Hz :  90%  ( 9.00 mm)
500 Hz :  93%  ( 9.26 mm)
```

是**软饱和**不是开关。官方示例用 `dt=0.002`（500Hz）—— 不是需要 2kHz，而是留了余量。
**选 500Hz。**

> 之前误判为"需要 2000Hz"，是因为测试脚本进入 END_POSE 后没有保持预热就直接下发，
> 且只测了单臂高频率。真实门槛是 ~300Hz。

## 2. 到位死区 = 0.7mm

三组不同幅度的目标，**差值恒定**：

| 目标 | 实际到达 | 差值 |
|---|---|---|
| 30 mm | 29.44 mm | 0.56 mm |
| 10 mm | 9.26 mm | 0.74 mm |
| 8 mm | 7.30 mm | 0.70 mm |

这是**到位死区**，不是增益不足。推论很重要：

> **如果指令目标只领先实测位置 0.2~0.3mm，控制器判定已到位，完全不动。**

这一条直接决定了桥接必须怎么写（见 §4）。

## 3. 速度能力

500Hz 下发 +30mm，10ms 采样：

```
t=0.022  0.28mm     t=0.090   9.36mm
t=0.034  1.23       t=0.102  11.09
t=0.046  2.70       t=0.114  12.42
t=0.058  4.96       t=0.126  14.01
t=0.070  6.98       峰值 200 mm/s @ t=0.138s
```

- **加速约 140ms 到 200mm/s**，30mm 用时约 0.3s
- 桥接里把指令速度上限定在 **150mm/s**，实测 120mm/s 圆轨迹 `act` 93~123，跟得住

## 4. 桥接架构（`robot/bridge/`）

```
Quest/PC ──TCP:9200 JSON──> [输入线程] ──cmd_v──> [伺服线程 500Hz] ──> gRPC
                                                      ^
                                 [读数线程 100Hz] ─────┘  measured pose
```

### 核心：积分绝对目标

```python
aim += v * dt          # 每周期积分, dt 用实测循环时间
set_end_pose(aim)      # 整机双臂 500Hz
```

**不能**写成 `target = measured + v*dt`。那样每周期目标只领先实测 0.2~0.3mm，
**掉进 0.7mm 死区，实测速度只有 1mm/s**（真踩过这个坑）。积分绝对目标后，
滞后自然累积到 `v × 响应时间`，越过死区，控制器才跟得上。

### 静止重锚

积分会让 `aim` 在停下时领先实测一小段。因此**静止 0.4s 后把 `aim` 重锚到实测位置**，
消除累积偏移。运动过程中**不**重锚（否则又掉回死区）。

### 频率预算（实测单次调用耗时）

```
set_end_pose x1          485 us   → 2062 Hz
set_end_pose x2 (双臂)  1001 us   →  999 Hz
get_end_pose             378 us
写2 + 读2               1817 us   → 550 Hz   ← 单线程塞不进 500Hz
```

所以**伺服线程只写（500Hz，48% 占用），读数交给独立线程（100Hz）**。
gRPC 调用会释放 GIL，两线程可并行。

实测稳定：`servo=496~500Hz`，`read=88~91Hz`。

### 输入协议

TCP `:9200`，JSON 行，单位 m/s、rad/s，**50~90Hz 即可**（桥接内部 500Hz 插值）：

```json
{"left":[vx,vy,vz,wx,wy,wz], "right":[...]}
```

## 5. 安全机制

| 机制 | 参数 | 实测表现 |
|---|---|---|
| 看门狗 | 0.3s 无输入 → 速度归零 | 输入中断后 40→24→11→5→0mm/s，**约1秒平滑停住，位置锁定不漂** |
| 限速 | 150 mm/s、45 °/s | 超出按比例缩放 |
| 偏移中止 | 相对起始位姿 >120mm | 62mm 时触发 `[ABORT]`，cmd 归零，滑行到 67.8mm 后原地保持 1.5s，退出码 1 |
| 写入失败 | 连续 20 次 | 中止 |
| 退出 | 主动回位 | 残差 1.3mm |

**中止后不自动回位**（回位可能撞到东西），只原地保持。

### 必须遵守的操作规则

1. `set_manipulator_control_mode` 是**整机生效**的 —— 每周期**双臂都必须给目标**，
   ���则未给目标的那只臂会被默认目标带走（历史事故：右臂 j1 转到 88.7° 锁死）。
2. 进入 END_POSE 后先**保持 ≥1.2s** 再运动（`PRIME_SEC`）。
3. 不要从零位附近做笛卡尔运动（病态位形，j1 曾为 18mm 摆动 0.215 rad）。
   安全位形 `[0, 1.0, -1.0, 0.0, 0.5, 0.0]`（肘部弯曲）。
4. 出现 `PositionTrackingLost`：`/safety_controller/reset` → `recover_exception` →
   `homing()` → `switch_controller_mode(1)`，**不要重试运动**。

## 6. 末端模式 vs 关节模式

对照实验得出的重要区别：

| | `set_end_pose` | `set_joint_positions` |
|---|---|---|
| 语义 | 绝对目标 + **控制器插值**，必须高频刷新 | 绝对目标，**一次下发即到位** |
| 频率要求 | ≥300Hz（实测） | 1 次 |
| 精度 | 死区 0.7mm | 0.011 rad |

关节模式因此很适合**复位**：用 `scripts/goto_pose.py` 在关节空间平滑移动到目标位形，
实测关节误差 0.011 rad（对末端是毫米级）。

## 7. 已知漂移

- **末端位置**：回位残差约 1.3~1.6mm/次，重锚机制不让它累积。
- **腕关节 j4**：END_POSE 反复运动后缓慢漂移（多次运行 0.002 → 0.114 rad，约 6.5°）。
  位置看不出来，但冗余自由度把误差分到了姿态上。**定期 `scripts/goto_pose.py zero` 回零。**

## 8. 用法

```bash
# 机器人上（SSH: xr@<robot>, 密码 123）
cd /home/xr/quest_webxr && PYTHONPATH=/home/xr/x2sdk/lib112b python3 -m robot.bridge.main --tcp 9200

# 注意: 旧速度模式的 --demo / tools/bridge_client.py 已随位置模式改造移除;
#       离线验证改用 tests/xr_cam_repro.py (无头浏览器跑真实页面)

# 部署：整个 robot/ + scripts/ 目录（put.py 只传单文件，目录用 scp -r）
scp -r robot scripts /home/xr/quest_webxr/
```

参数：`--servo-hz`(500) `--maxdev`(0.12) `--run-sec`(0=不限) `--status-hz` `--no-home`

## 9. 验证结果（端到端）

PC 58.8Hz 发送 / 机器人 500Hz 下发，10 秒圆轨迹（r=30mm, 60mm/s，三次完整画圆）：

```
cmd=60mm/s        act=51~67mm/s          跟踪一致
dev 0 → 59.3mm    2r=60mm                包络完整
右臂 dev=0.0mm                           全程未动
断开后 [STALE]    act→0, 停在29.4mm      6 秒纹丝不动
回位残差 L=1.3mm  R=0.1mm  j4=0.014      无漂移
```

其他已验证组合：20mm/s(r=10mm)、80mm/s(r=40mm)、120mm/s(r=50mm)，均正常。

## 10. 未做 / 下一步

- [ ] WebXR 层：Quest 浏览器手柄/手部位姿 → 速度指令 → 现有 TCP 接口
- [ ] 慢速平滑：3mm/s 能走（见下），但受 0.7mm 死区影响是**粘滑式**推进，
      每前进约 0.7mm 顿一下；要真正平滑的慢速需要微步/脉冲策略
- [ ] 姿态控制只做了角速度积分，未做朝向对齐（VR 手柄朝向 → 末端朝向）
- [ ] 夹爪 `H/G` 控制尚未接入
- [ ] 腰/头控制尚未接入

### 低速实测（推翻了"低速走不动"的猜测）

| 指令速度 | 结果 |
|---|---|
| 120 mm/s | maxdev 98.1 = 2r，完整 |
| 80 mm/s | maxdev 78.6 = 2r，完整 |
| 20 mm/s | maxdev 20.0 = 2r，完整 |
| 10 mm/s | maxdev 16.4 = 2r，完整，`act` 均值 10 |
| 3 mm/s | maxdev 8.7 = 2r，完整 |

积分绝对目标后，滞后会自行累积越过死区，**没有速度下限**。
但低速时 `act` 这个指标不再可信 —— 它是相邻两次 89Hz 采样的位置差，
低速下位置量化噪声会盖过真实速度（3mm/s 时读到 2~9mm/s 乱跳）。

---

# 事故记录

## 2026-11-26 突然掉电 → 机械臂坠落成竖直态

**经过**：WebXR 端到端测试过程中机器人突然掉电（原因未查明，用户反馈"就这样突然没了"），
左臂失去动力后靠重力坠落成竖直下垂。断电前左臂正在做 +X 方向运动。

**故障码**：

```
/application/error_codes
  error_code=262423  level=3
  exception="PositionTrackingLost"        ← 刚掉电时
  exception="PosLimitUnrecoverable"       ← 执行过一次 recover_exception 后
  frame_id="ex001_safety_controller"
```

**关节读数（坠落静止后）**：

```
left_arm_joint1   -0.1252
left_arm_joint2   -6.2028    ← 下限 0.0, 超出 6.2 rad
left_arm_joint3   -0.0025
left_arm_joint4   -0.0097
left_arm_joint5    0.0769
left_arm_joint6   -0.0017
末端 = (0.0043, -0.0124, -0.0056) ≈ 原点
```

**诊断**：机械位置其实是**全部关节 ≈ 0**（手臂笔直下垂），末端的正解也印证了这一点。
问题是 `j2` 的编码器计数器在坠落时**绕过了 −2π**（`−6.2028 ≈ 0.0806 − 2π`），
安全控制器按原始读数判定越限，于是锁死。**不是机械损坏，是编码器参考丢失。**

**已排除**：
- `/socketcan_bridge/recover_can` → `"No CAN interface needs recovery"`，不是总线的陈旧帧。
- 读数在多次采样间完全一致（不是抖动/丢帧）。
- 手臂仍在保持（`eff` 非零），不是瘫软状态。

### 恢复尝试清单（全部无效，勿重复）

| 调用 | 返回 | 故障码变化 |
|---|---|---|
| `/safety_controller/reset` | `success: true` | 不变 |
| `/realtime_controller_manager/recover_exception` | `success: true` | → `PosLimitUnrecoverable` |
| `/socketcan_bridge/recover_can` | `"No CAN interface needs recovery"` | 不变 |
| `/application/recover_exception` | `res: true, error_code: 0` | 不变 |
| `/realtime_controller_manager/switch_controller_mode` mode=1 | `{"status": 2}` FAILED | 不变 |

**结论**：控制器处于硬故障，拒绝一切模式切换，rosbridge 层已无可用手段。
需要走**官方 WebUI**（`http://192.168.40.10/`）的回零/恢复流程重新建立编码器参考，
或重启对应控制容器（注意：重启期间可能失去抱闸保持力矩，手臂会再次坠落）。

### 这次事故新增的安全规则

5. **随时可能失去动力。** 掉电时手臂靠重力自由坠落，SDK 路径没有任何保护。
   操作时**绝不站在手臂下方或运动范围内**，VR 遥操作时人离机器人至少一臂距离。
6. **坠落之后不要直接做笛卡尔运动。** 先确认关节读数在限位内、故障码为空，
   再用关节空间（`scripts/goto_pose.py`）回到安全位形，最后才允许 `set_end_pose`。
7. **编码器可能绕圈。** 关节读数若出现 `x − 2πn` 形式的越限值，说明计数器被带过一圈，
   机械位置可能完全正常。这种情况普通 reset 清不掉，必须重新回零。

---

# WebXR 控制层

## 架构

```
Quest 浏览器 --wss--> serve.py (PC, TLS+静态页+WS) --tcp--> servo_bridge.py (机器人) --gRPC--> 机械臂
                        ^                                          |
                        └──────── 状态行 {"type":"status"} ─────────┘
```

## 控制模型：离合式位移→速度

- **按住扳机**建立原点，手部相对位移映射成速度：`v = dp * 3.0 /s`，5cm ≈ 全速 150mm/s。
- **松开扳机**立刻归零（延迟 <1 帧）。
- **按住握持**进入慢速（35%），用于精细对位。
- 旋转同理：腕部相对转角 × 1.5 /s，上限 45°/s。
- 死区：平移 1.5mm、转动 0.05rad，防止手抖和缓漂。
- 手柄掉线 → 该臂立即归零。

选这个模型而不是"1:1 直接映射末端位姿"，是因为配合桥接的积分式目标：
松手即停、不累积漂移、近中心位移小所以速度低、可精确控制。

## 坐标映射

参考系 `local-floor`（x=右, y=上, z=后）→ 机器人末端系（X=前, Y=左, Z=上）：

```js
robot_x = -dp.z    robot_y = -dp.x    robot_z = dp.y
```

再由 `?yaw=<度>` 绕竖直轴旋转，用于适配操作者站位朝向。

## 用法

```bash
# PC 上（自动探测本机 IP 并签发证书）
python relay/serve.py --port 8443 --tcp-target 192.168.40.10:9200

# 机器人上
cd /home/xr/quest_webxr && PYTHONPATH=/home/xr/x2sdk/lib112b python3 -m robot.bridge.main --tcp 9200

# Quest 浏览器打开
https://<PC-IP>:8443/xr
```

自签证书会告警，点"继续前往"即可。若 Quest 上 WebXR 被判定为不安全，
改用 `adb reverse tcp:8443 tcp:8443` + `http://localhost:8443/xr`（localhost 属于安全上下文）。
**电脑上不开 VR 也能测**：页面有"桌面预览"，用 WASD/RF/QE/Shift 走同一条速度通道。

## 验证结果

Chromium（Edge 158）+ CDP 自动化测试，`tools/xr_page_test.py`：

```
secure ctx true   navigator.xr true   WSS 已连接   JS 异常 0
S.cmd.left = [0.15,0,0,0,0,0]  按住 W     ← 恰好是 VMAX
S.cmd.left = [0,0,0,0,0,0]     松开 W
W+S 同时 = 全部 0                          ← 轴抵消正确
机器人状态回传：servo=499Hz read=89Hz      ← HUD 有数据
```

> 以上端到端验证（含 `S.cmd`、`ws_probe.py`）是**速度模式时代**的记录，位置模式改造后已不适用。
> 现在的离线验证改用 `tests/xr_cam_repro.py`（无头浏览器跑真实页面，假机器人按位置协议应答）。

## 待办

- [ ] Quest 真机验证 XR 位姿读取与坐标映射（本次未完成，掉电中断）
- [ ] 夹爪 H/G 控制接入
- [ ] 腰升降 / 头部控制接入
- [ ] 双人/多客户端同时连接时的权限仲裁（目前最后一个断开者会触发归零）
