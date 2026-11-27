from enum import StrEnum


class Role(StrEnum):
    ADMIN = 'admin'
    ANALYST = 'analyst'
    VIEWER = 'viewer'


class RunStatus(StrEnum):
    COMPLETED = 'completed'
    FAILED = 'failed'


class Decision(StrEnum):
    APPROVED = 'approved'
    REJECTED = 'rejected'


class CorrectionStatus(StrEnum):
    OPEN = 'open'          # 已开单，尚未提交
    APPLIED = 'applied'    # 已生效，新版台账随预报一起可用
    RETURNED = 'returned'  # 开单后台账有过改动，整单退回
