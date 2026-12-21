"""桥接常量 (唯一来源)。

注意: MAXDEV / MAXDEV_R / HARDDEV 会被 main() 按命令行参数覆盖,
所以 core/main 里必须走 `config.XXX` 运行时取值, 不能 from ... import。
"""

from ..poses import POSES


SERVO_HZ = 500          # 下发频率 (标定: >=300Hz, 500Hz 到位 93%)
READ_HZ = 100           # 实测位姿采样频率
HEAD_HZ = 50            # 头部伺服刷新率 (单独线程; 原先和夹爪/升降/底盘挤在 20Hz)
CHASSIS_HZ = 30         # 底盘速度重发频率 (单独线程; 速度指令间距必须均匀)
GRIP_HZ = 30            # 夹爪限速斜坡刷新率 (单独线程; aux_loop 被回读拖到 ~12Hz)
# 位移边界: 0 = 关闭。
# 为什么默认关闭: 夹住位置目标后, 姿态仍在继续积分, 逆解只能靠扭转腕关节去凑,
# 实际表现是"腕关节自己乱转", 反而更危险。要开就显式给正数。
MAXDEV = 0.0            # m, 浮动框 (左臂), 0=不限
MAXDEV_R = 0.0          # m, 浮动框 (右臂), 0=不限
HARDDEV = 0.0           # m, 绝对包络 (相对启动位置), 0=不限
WATCHDOG = 0.30         # s
PRIME_SEC = 1.2         # 进入 END_POSE 后的保持时间

SIDES = ("left", "right")

# ---- 外围子系统 (实测值) ----
GRIPPER_MAX = 1.5       # 夹爪实际有效范围 0..1.5 (文档写 4.5, 实测只到 1.51)
GRIP_RATE = 3.0         # 夹爪目标变化上限 (单位/秒, 全行程 1.5 约 0.5s; 原来直接跳变)
LIFT_MAX = 0.78         # 升降台行程 m
SAFE_JOINTS = POSES["safe"]   # 复位位形 (唯一真相源: robot/poses.py)
CHASSIS_VMAX = 0.35     # m/s
CHASSIS_WMAX = 0.8      # rad/s
CHASSIS_TIMEOUT = 0.40  # s, 超时即发 0 速度
# ---- 头部 (实测限位再留余量) ----
# X1 标称 pitch [-0.06, 0.90] / yaw [-1.20, 1.20]; 但左右转到底时电机会顶住
# 硬限位发出异响, 所以内侧收 0.08 rad (≈4.6°)。头部与双臂解耦, 关节回位
# (to_safe/reset) 期间头部照常可动。
HEAD_PITCH_MIN = -0.06
HEAD_PITCH_MAX = 0.90
HEAD_YAW_MAX = 1.12

# ---- 腕部精准模式 ----
# 腕部锁住时，摇杆对工具 z 轴的偏移上限 (rad)。
# j6 标称限位约 ±1.745 rad；这里只允许在锁定安全位附近微调，留足余量。
WRIST_LIMIT = 1.20

CAM_FPS = 30            # 相机帧率 (SDK 流原生 30fps)
CAM_W = 1280            # 头部相机宽度 (原生 1280x720, 再大是插值)
CAM_W_ARM = 640         # 左右臂相机宽度
CAM_BITRATE = 4000      # 头部 kbps
CAM_BITRATE_ARM = 1500  # 左右臂 kbps
CAM_GOP = 30            # 关键帧间隔 (帧), 30fps 约 1s
CAM_FRAG_MS = 50        # fMP4 分片时长 ms; 30fps 下实际约 2 帧 (66ms) 一片。
                        # 100ms 时 muxer 要收满 3 帧才吐, 端到端多 100~200ms。
