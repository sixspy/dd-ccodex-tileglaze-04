"""tileglaze-04 领域规则错误（携带 HTTP 状态码，供 app 统一映射）。"""
from __future__ import annotations


class MesRuleError(Exception):
    """MES 业务规则错误基类。"""

    status_code = 400


class RecipeSealedError(MesRuleError):
    """甲写法：窑车已结批贴封条，釉方改写在同一事务内被拒绝。"""

    status_code = 409

    def __init__(self, message: str, *, car_no: str | None = None, seal_no: str | None = None):
        super().__init__(message)
        self.car_no = car_no
        self.seal_no = seal_no


class RecipeAuthzError(MesRuleError):
    """登录席位越权改格（如窑操班长直接改正式釉方点）。"""

    status_code = 403


class YiPromotionError(MesRuleError):
    """乙写法：影子扣留改笔升正/解批条件不成立。"""

    status_code = 409
