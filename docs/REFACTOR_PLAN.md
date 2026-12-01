# 项目结构重构计划（v2 · 已按确认的决策修订）

> **状态：全部完成 —— P0 ✅  P1 ✅  P2 ✅  P3 ✅  P4 ✅  P5 ✅**
> 记录时间：2026-11-29。
> v2 变更：包名定 `robot/`；`scripts/` 放仓库根；旧页面与 `vision_frozen` 进 `docs/ref/`；
> `reset` 永远指回零位（`zero`）；`to_safe` 指回安全位形（`safe`）。

---

## 1. 现状问题（有证据）

| # | 问题 | 证据 |
|---|---|---|
| 1 | **文件散落，无分层** | 根目录混着 `xr.html`、`serve.py`、3 个旧页面、2 个 PS 脚本、`robot.json`、`README.md` |
| 2 | **`src/` 混角色** | 机器人运行时 `servo_bridge.py` 与一次性脚本 `joint_move.py` 放一起 |
| 3 | **`servo_bridge.py` 是巨石** | 908 行；`class Bridge` 116–739 行（623 行、20+ 方法） |
| 4 | **安全位形散落且不一致** | 桥接、脚本、文档各写一份，数值对不上 |
| 5 | **缺运维脚本** | 没有「回零位」入口、没有只读状态快照 |
| 6 | **死代码在树里** | `vision_frozen/`、3 个旧页面、`start_vision.ps1`（引用已移动的 cams.html） |

---

## 2. 目标结构（按「跑在哪」分层）

```
quest_webxr/
├── README.md
├── robot.json                  # 机器人 IP/端口
│
├── web/                        # ① 浏览器里跑的
│   ├── xr.html
│   └── index.html
│
├── relay/                      # ② PC 上跑的
│   └── serve.py
│
├── robot/                      # ③ 机器人上跑的（Python 包）
│   ├── __init__.py
│   ├── bridge/                 # servo_bridge 拆分后的包（§3）
│   ├── poses.py                # 命名位形，唯一真相源（§4）
│   └── joint_move.py           # 通用关节平滑移动（被复用）
│
├── scripts/                    # 运维 CLI（§5，从仓库根跑）
│   ├── goto_pose.py
│   ├── to_safe.py              # to_safe：回 safe
│   └── read_state.py
│
├── tests/                      # 无头验证（xr_cam_repro 等）
├── tools/                      # PC 端诊断（现有 21 个）
├── docs/                       # 全部文档
│   ├── ref/                    # 参考/历史：旧页面 + vision_frozen
│   └── ...                     # 现有 md / html / 图片
└── certs/
```

**启动方式（方案 B：模块入口，无 shim）**：

```bash
# 机器人（把整个目录上传到 /home/xr/quest_webxr/，从该目录启动）
cd /home/xr/quest_webxr
PYTHONPATH=/home/xr/x2sdk/lib112b python3 -m robot.bridge.main --tcp 9200
PYTHONPATH=/home/xr/x2sdk/lib112b python3 scripts/goto_pose.py safe

# PC
python relay/serve.py --port 8080 --tcp-target 192.168.40.10:9200
```

> 旧的 `python3 /home/xr/servo_bridge.py` **不再保留兼容 shim**；
> 机器人上的部署等重构完成后再传（"后期再传"）。

---

## 3. `servo_bridge.py` 拆分方案

一个 `Bridge` 类拆成「组合关系」的小模块，每个 40–130 行：

| 模块 | 内容 | 状态 |
|---|---|---|
| `bridge/config.py` | 全部常量（MAXDEV 等会被 main 覆盖，故走 `config.XXX` 运行时取值） | ✅ |
| `bridge/math3d.py` | `q_mul/q_from_rotvec/q_norm/_new_pose/_dist/_sides_of` | ✅ |
| `bridge/servo.py` | `ServoMixin`：位置模式伺服循环（500Hz）、看门狗、瞬移检测 | ✅ |
| `bridge/reader.py` | `ReaderMixin`：100Hz 读数 + 关节 | ✅ |
| `bridge/peripherals.py` | `AuxMixin`：夹爪/头部/升降/底盘 + 回读。**不能叫 `aux.py`**（AUX 是 Windows 保留设备名，文件写不进去） | ✅ |
| `bridge/camera.py` | `CameraMixin`：相机取帧/降采样/推流 | ✅ |
| `bridge/reset.py` | `ResetMixin`：`reset`(→zero) / `to_safe`(→safe) | ✅ |
| `bridge/status.py` | `StatusMixin`：`status_dict`/`status_line` | ✅ |
| `bridge/core.py` | `Bridge` 核心：状态 + 生命周期 + 位置接口，组合上述 mixin | ✅ |
| `bridge/tcp_input.py` | TCP 协议 + 广播 + 客户端循环 | ✅ |
| `bridge/main.py` | argparse + 入口（`python -m robot.bridge.main`） | ✅ |
| `bridge/__init__.py` | 导出 `Bridge` / `main` | ✅ |

**原则**：
- `Bridge` 只做「装配 + 对外接口」，不再实现细节。
- 每个模块可单独 import 测试（配假 `x2robot` stub）。
- **只搬不改**：用 `tcp_status` 输出与 `xr_cam_repro` 做基线对比。

---

## 4. 命名位形（`robot/poses.py`）—— 唯一真相源

三处散落位形统一到一处：

```python
JOINT_LIMITS = {  # 从 joint_move.py 迁来（文档标称值）
    "lower": [-2.792, 0.0, -3.14, -1.57, -1.4, -1.745],
    "upper": [ 2.792, 3.44, 3.14,  1.57,  1.4,  1.745],
}

POSES = {
    "zero":     [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],       # 零位（病态位形，仅参考）
    "safe":     [0.0, 0.90, -0.38, 0.0, 0.0, 0.0],    # = 现 SAFE_JOINTS（复位目标 / 安全位置1）
}
```

`servo_bridge` 的 `reset`/`to_safe`、`goto_pose` 全部从这里取，**不再各自硬编码**。

---

## 5. 运维脚本（`scripts/`，从仓库根跑）

| 脚本 | 状态 | 作用 | 语义 |
|---|---|---|---|
| `goto_pose.py` | 新增 | 平滑移动到命名位形，默认 `safe` | **只动关节，不碰故障码**；`--left/--right/--both`、`--speed`、`--max-step`、`--dry-run` |
| `to_safe.py` | 新增 | to_safe：双臂平滑回 `safe` | 复用 `goto_pose` + `joint_move` 插值 |
| `read_state.py` | 新增 | 只读快照：关节角 / 末端位 / 电量 / 故障码 / 工作模式 | 纯读，无副作用 |

**`reset` vs `to_safe`**：

| | `reset`（回 zero） | `to_safe`（回 safe） |
|---|---|---|
| 脚本 | `goto_pose.py zero` | `scripts/to_safe.py` / `goto_pose.py safe` |
| 做法 | 平滑关节移动回 `zero` | 平滑关节移动到 `safe` |
| 动故障码 | 不动 | 不动 |
| 风险 | 低（限位 + 插值 + 增量上限） | 低（限位 + 插值 + 增量上限） |

---

## 6. 迁移步骤（低风险优先，每步可回滚）

| 阶段 | 内容 | 验证 |
|---|---|---|
| ✅ **P0 基线** | `git init`（已完成，基线 `b4db2f8`）；`.gitignore` 忽略 certs/缓存/临时图 | 基线快照存档 |
| ✅ **P1 纯移动** | 已建 `web/ relay/ docs/ref/`；`xr.html`→`web/`、`serve.py`→`relay/`；旧页面 + `vision_frozen`→`docs/ref/`；`start_vision.ps1` 删除；`serve.py` 静态根改 `web/`、`/` 改 302→`/xr`、证书默认 `ROOT/certs` | 已验证：`/` 302、`/xr` 200（注入构建号）、harness 245 帧无报错 |
| ✅ **P2 拆分桥接** | 已按 §3 拆成 `robot/bridge/` 包（12 个模块，最大 232 行）；`src/servo_bridge.py` 删除；`joint_move.py` 移到 `robot/`；入口 `python -m robot.bridge.main` | `py_compile` 全过；假 `x2robot` stub 下 24 个方法齐全、MRO 正确、`config` 覆盖生效。**机器人上空载冒烟待做** |
| ✅ **P3 位形与脚本** | `robot/poses.py`（`zero`/`safe` 唯一真相源）；`joint_move.py` 重构为库+CLI；`scripts/{goto_pose,to_safe,read_state}.py`；`_do_pose_move` 复用 `joint_move.move` | 假臂跑 `move()` 收敛 residual=0；`stop` 回调生效；`check_limits` 越限检出 |
| ✅ **P4 清死代码** | 旧页面 + `vision_frozen` → `docs/ref/`；`start_vision.ps1` 删除 | 入口不再引用 |
| ✅ **P5 文档同步** | README / MIGRATION / PROJECT / ENDPOSE / guide.html 路径与命令全部更新（`robot/bridge/`、`-m robot.bridge.main`、`scp -r`、scripts） | 文档命令逐条可跑 |

---

## 7. 风险

1. **本机没有 SDK，机器人端代码不能真跑** → 用假 `x2robot` stub 做单测；最终必须上机（空载、限速、急停在手）。
2. **改路径会动运行手册**：`serve.py` 的 `HERE`/静态根、`start_tunnel.ps1`、README、docs 里的所有命令。
3. **拆分必须"只搬不改"**，否则混入行为变化，难以定位。
4. **`docs/ref/` 里的旧页面**：`index.html` 原本链接 `vision_frozen/cams.html` 和 `quest_vr_control.html`，移走后相对链接会断（作为参考文件可接受）。

---

## 8. 已确认的决策

| # | 决策 |
|---|---|
| 1 | 包名用 `robot/` |
| 2 | `scripts/` 放**仓库根**（从仓库根启动，`robot` 是包） |
| 3 | 旧页面 + `vision_frozen` → `docs/ref/` |
| 4 | `reset` 永远 = 回零位（`zero`） |
| 5 | `to_safe` = 回安全位形（`safe`），脚本 `scripts/to_safe.py` |
| 6 | 启动统一用 **方案 B**（`python3 -m robot.bridge.main`），**不做兼容 shim**；机器人部署后期再传 |

**唯一待确认**：机器人上旧的启动命令
`PYTHONPATH=/home/xr/x2sdk/lib112b python3 /home/xr/servo_bridge.py --tcp 9200`
要不要继续能用（在 `/home/xr/` 放 shim），还是直接改成 `-m robot.bridge.main`。
