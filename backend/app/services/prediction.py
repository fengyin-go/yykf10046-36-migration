"""预测结果领域服务：低置信度自动标记需要人工复核，关联模型版本和分类树。

登记入口已迁移到版本化契约编排（``app.contracts.intake``）：
- 旧格式（字符串分数自由字典）仍走原 ``POST /api/prediction`` 接口，
  由 ``register_legacy`` 做幂等签收并保留原始字段；
- 新版结构化契约走 ``POST /api/prediction/v2``（或通用入口的信封分派），
  核验模型身份/分数/类别属于同一预测后采纳，否则挂起待补并出回执。
"""
from __future__ import annotations

from typing import Any

from app.contracts import intake as contract_intake
from app.services.base import BaseModuleService
from app.store import store


class PredictionService(BaseModuleService):
    MODULE = "prediction"
    ENTITY = "预测结果"
    OPERATION_TERM = "确认预测"
    LIST_FIELDS = ["案例编号", "预测类别", "置信度", "模型版本", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["案例编号", "预测类别", "置信度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认预测": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """原接口登记：委托契约层做必填核对、幂等重投与签收台账。"""
        missing = [
            field for field in self.REQUIRED_FIELDS
            if values.get(field) is None or not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        outcome = contract_intake.register_legacy(values)
        if outcome.kind == "invalid":
            return None, outcome.body.get("missing", self.REQUIRED_FIELDS)
        return outcome.action_entry or outcome.body.get("entry"), []

    def _check_confidence_threshold(self, confidence: float) -> bool:
        """检查置信度是否低于阈值，低于阈值需要人工复核。

        阈值在业务模块里是自由文本，解析失败的规则跳过而不是让动作接口 500。
        """
        rules = store.rows("confidence")
        for rule in rules:
            if rule.get("status") == "已确认":
                try:
                    threshold = float(rule.get("最低阈值", 50))
                except (TypeError, ValueError):
                    continue
                if confidence < threshold:
                    return True
        return False

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if target == "已确认":
            try:
                conf = float(entry.get("置信度", 100))
            except (TypeError, ValueError):
                conf = 100.0
            if self._check_confidence_threshold(conf):
                entry["abnormal"] = True
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        return entry, f"{self.ENTITY}已{action}"
