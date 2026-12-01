"""x2robot.sdk 替身: 只要名字和构造参数对得上即可。"""


class _Enum:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class RobotWorkMode(_Enum):
    SDK = 1


class ManipulatorControlMode(_Enum):
    MANIPULATOR_END_POSE = 2
    MANIPULATOR_JOINT_POSITIONS = 3


class ChassisControlMode(_Enum):
    VELOCITY = 4


class _Msg:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)

    def __repr__(self):
        return "%s(%s)" % (type(self).__name__,
                           ", ".join("%s=%r" % (k, v) for k, v in vars(self).items()))


class RobotModeParam(_Msg):
    pass


class ManipulatorControlModeParam(_Msg):
    pass


class ChassisControlModeParam(_Msg):
    pass


class ChassisVelocity(_Msg):
    pass


class GripperPosition(_Msg):
    pass


class HeadPose(_Msg):
    pass


class LiftPosition(_Msg):
    pass


class JointPositions(_Msg):
    pass
