"""命名关节位形 —— 唯一真相源。

所有「去某个位形」的代码（桥接复位、goto_pose、reset）都从这里取，

单位: 弧度, 顺序 [j1..j6]。
"""

# Quanta X1 标称关节限位（文档值）
JOINT_LIMITS = {
    "lower": [-2.792, 0.0, -3.14, -1.57, -1.4, -1.745],
    "upper": [2.792, 3.44, 3.14, 1.57, 1.4, 1.745],
}

POSES = {
    # 零位: 病态位形，位于奇异点附近，只做参考，不做笛卡尔运动
    "zero": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    # 安全位形: 肘部弯曲，复位目标（桥接 [reset] 就是回这里）
    "safe": [0.0, 0.90, -0.38, 0.0, 0.0, 0.0],
    # 锁定腕部时的安全位: 2026-12-14 在安全位实测后左右归一化对称。
    # 只在腕部锁定模式下作为 to_safe 目标; 正常 safe 仍是上面那组。
    "safe_lock": [-0.003260, 0.670724, -0.246393, -0.376899, 0.004006, -0.013542],
}

# 锁定腕部时的工具世界朝向 (左右实测四元数归一化平均, 对应 safe_lock 位形)
# 锁定期间姿态目标固定为这个四元数, 位置仍跟手。
LOCK_QUAT = [-0.006746, 0.023709, 0.000528, 0.999696]

# 兼容旧名: 桥接里 status_dict 报的是这个
SAFE_JOINTS = POSES["safe"]
LOCK_SAFE_JOINTS = POSES["safe_lock"]

LOWER = JOINT_LIMITS["lower"]
UPPER = JOINT_LIMITS["upper"]


def get(name):
    """按名字取位形; 名字不存在时抛 KeyError。"""
    return POSES[name]


def check_limits(target):
    """返回越限列表 [(index, value, lo, hi), ...]; 全部合法时为空。"""
    return [(i, v, LOWER[i], UPPER[i]) for i, v in enumerate(target)
            if not (LOWER[i] - 1e-6 <= v <= UPPER[i] + 1e-6)]
