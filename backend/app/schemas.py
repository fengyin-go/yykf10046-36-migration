"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field
from pydantic import AliasChoices

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    """通用登记报文。

    历史形状为 ``{"values": {模块字段...}}``，所有模块保持不变。
    预测模块同时兼容版本化信封：顶层或 ``values`` 内携带
    ``result``（结构化模型输出）与 ``credential``（新旧契约对照凭据），
    路由会分派到契约入库服务；这些附加字段对其余模块无影响。
    """

    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None
    result: dict[str, Any] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "result", "model_output", "modelOutput", "prediction_result",
            "predictionResult", "structured_result", "structuredResult",
            "model_output", "模型结果", "结构化结果", "模型输出",
        ),
    )
    credential: dict[str, Any] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "credential", "comparison_credential", "comparisonCredential",
            "mapping_credential", "mappingCredential", "contract_credential",
            "contractCredential", "comparison", "mapping",
            "对照凭据", "契约对照凭据", "新旧对照凭据", "新旧预测契约对照凭据",
        ),
    )
    delivery_id: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
