"""版本化预测结果契约（Pydantic 2.14.3）。

包含三类模型：

1. :class:`LegacyPredictionContract` —— v1 旧格式的规范形状：字符串分数。
   通用 ``POST /api/prediction`` 仍接受自由字典，本模型用于构建期兼容校验与
   旧值核对，不强制旧归因端改造。
2. :class:`StructuredPredictionResult` —— v2 模型输出：模型身份、数值分数、
   类别、``prediction_id`` 必须同属一次预测运行。
3. :class:`ContractComparisonCredential` —— 新旧预测契约对照凭据，把 v1 字符串
   分数与 v2 结构化结果逐字段对照；服务端会独立复核凭据内容，不信任其自称结论。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic import AliasChoices

from app.contracts.versions import CONTRACT_V1, CONTRACT_V2

ScoreScale = Literal["ratio", "percent"]


class LegacyPredictionContract(BaseModel):
    """v1 旧归因端预测登记的规范契约：``置信度`` 必须是字符串且原样保留。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    case_ref: str = Field(
        min_length=1,
        validation_alias=AliasChoices("案例编号", "case_ref", "caseId"),
        description="案例编号（旧字段“案例编号”）",
    )
    category: str = Field(
        min_length=1,
        validation_alias=AliasChoices("预测类别", "category"),
        description="预测类别（旧字段“预测类别”）",
    )
    score_raw: str = Field(
        min_length=1,
        validation_alias=AliasChoices("置信度", "score", "confidence"),
        description="旧格式字符串分数，例如 '0.87' 或 '87%'；登记后逐字保留",
    )
    model_version: str | None = Field(
        default=None,
        validation_alias=AliasChoices("模型版本", "model_version", "modelVersion"),
    )
    source: str | None = Field(
        default=None,
        validation_alias=AliasChoices("来源", "收集渠道", "来源接口", "数据来源", "source"),
    )
    request_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("请求编号", "幂等键", "投递编号", "request_id", "idempotency_key"),
    )


class ModelIdentity(BaseModel):
    """模型身份：身份 id 与版本必须能在模型目录中对上，且与本次预测绑定。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    model_id: str = Field(
        min_length=1,
        validation_alias=AliasChoices("model_id", "modelId", "modelID", "模型ID", "模型标识", "id"),
    )
    model_version: str = Field(
        min_length=1,
        validation_alias=AliasChoices("model_version", "modelVersion", "modelVer", "模型版本", "version"),
    )
    model_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("model_name", "modelName", "模型名称", "name"),
    )
    run_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("run_id", "runId", "运行编号"),
    )


class StructuredPredictionResult(BaseModel):
    """v2 结构化模型输出：模型身份、分数、类别由同一个 ``prediction_id`` 串起。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    contract: Literal["prediction.contract/v2"] = CONTRACT_V2
    prediction_id: str = Field(
        min_length=1,
        validation_alias=AliasChoices(
            "prediction_id", "predictionId", "predictionID", "预测编号", "预测ID",
        ),
        description="同一次预测运行的唯一标识；模型身份/分数/类别必须共享它",
    )
    case_ref: str = Field(
        min_length=1,
        validation_alias=AliasChoices("case_ref", "caseRef", "caseId", "案例编号"),
    )
    category: str = Field(
        min_length=1,
        validation_alias=AliasChoices("category", "预测类别", "类别"),
    )
    score: float = Field(
        ge=0,
        le=100,
        validation_alias=AliasChoices("score", "置信度", "分数", "confidence"),
        description="数值分数；ratio 尺度为 [0,1]，percent 尺度为 [0,100]",
    )
    score_scale: ScoreScale = Field(
        default="ratio",
        validation_alias=AliasChoices("score_scale", "scoreScale", "分数尺度", "scale"),
    )
    model: ModelIdentity = Field(
        validation_alias=AliasChoices("model", "model_identity", "modelIdentity", "模型身份", "模型"),
    )
    source: str | None = Field(
        default=None,
        validation_alias=AliasChoices("source", "来源", "来源接口", "数据来源"),
    )
    request_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("request_id", "requestId", "请求编号", "投递编号", "delivery_id"),
    )
    produced_at: datetime | None = Field(
        default=None,
        validation_alias=AliasChoices("produced_at", "producedAt", "产出时间", "produced"),
    )
    reasoning: str | None = Field(
        default=None,
        validation_alias=AliasChoices("reasoning", "rationale", "判定依据", "理由"),
    )
    probabilities: dict[str, float] | None = None


class CredentialLegacySide(BaseModel):
    """对照凭据中记录的 v1 旧契约侧快照（字符串分数原样）。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    case_ref: str = Field(validation_alias=AliasChoices("case_ref", "caseRef", "案例编号"))
    category: str = Field(validation_alias=AliasChoices("category", "预测类别", "类别"))
    score_raw: str = Field(
        min_length=1,
        validation_alias=AliasChoices("score_raw", "scoreRaw", "score", "置信度", "旧字符串分数"),
    )
    model_version: str | None = Field(
        default=None,
        validation_alias=AliasChoices("model_version", "modelVersion", "模型版本"),
    )
    source: str | None = Field(default=None, validation_alias=AliasChoices("source", "来源", "来源接口"))


class CredentialStructuredSide(BaseModel):
    """对照凭据中记录的 v2 新契约侧快照，必须与模型输出逐字段一致。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    prediction_id: str = Field(validation_alias=AliasChoices("prediction_id", "predictionId", "预测编号"))
    case_ref: str = Field(validation_alias=AliasChoices("case_ref", "caseRef", "案例编号"))
    category: str = Field(validation_alias=AliasChoices("category", "预测类别", "类别"))
    score: float = Field(ge=0, le=100, validation_alias=AliasChoices("score", "分数", "置信度"))
    score_scale: ScoreScale = Field(
        default="ratio",
        validation_alias=AliasChoices("score_scale", "scoreScale", "分数尺度", "scale"),
    )
    model_id: str = Field(validation_alias=AliasChoices("model_id", "modelId", "模型ID", "模型标识"))
    model_version: str = Field(validation_alias=AliasChoices("model_version", "modelVersion", "模型版本"))


class ContractComparisonCredential(BaseModel):
    """新旧预测契约对照凭据。

    由迁移网关随新版登记一并提交，证明同一预测在两种契约下的字段对照关系。
    服务端不会只信凭据的 ``claimed_verdict``，而是重新计算全部对照项。
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    credential_id: str = Field(
        default_factory=lambda: f"CRED-{datetime.now():%Y%m%d%H%M%S}-{id(object()) & 0xffff:04x}",
        validation_alias=AliasChoices("credential_id", "credentialId", "credentialID", "凭据编号"),
    )
    contract_from: Literal["prediction.contract/v1"] = Field(
        default=CONTRACT_V1, validation_alias=AliasChoices("contract_from", "contractFrom", "旧契约版本")
    )
    contract_to: Literal["prediction.contract/v2"] = Field(
        default=CONTRACT_V2, validation_alias=AliasChoices("contract_to", "contractTo", "新契约版本")
    )
    mapping_version: str = Field(
        default="prediction-field-mapping/1.0",
        validation_alias=AliasChoices("mapping_version", "mappingVersion", "映射版本"),
    )
    prediction_id: str = Field(
        validation_alias=AliasChoices("prediction_id", "predictionId", "预测编号")
    )
    case_ref: str = Field(validation_alias=AliasChoices("case_ref", "caseRef", "案例编号"))
    legacy: CredentialLegacySide = Field(
        validation_alias=AliasChoices(
            "legacy", "legacy_side", "legacySide", "old_side", "old", "v1", "旧契约侧", "旧侧",
        )
    )
    structured: CredentialStructuredSide = Field(
        validation_alias=AliasChoices(
            "structured", "structured_side", "structuredSide", "new_side", "new", "v2",
            "新契约侧", "新侧", "model_result",
        )
    )
    issued_at: datetime | None = Field(
        default=None, validation_alias=AliasChoices("issued_at", "issuedAt", "签发时间")
    )
    issuer: str | None = Field(default=None, validation_alias=AliasChoices("issuer", "签发方", "出具方"))
    claimed_verdict: Literal["compatible", "incompatible"] | None = Field(
        default=None,
        validation_alias=AliasChoices("claimed_verdict", "claimedVerdict", "自称结论"),
    )
    claimed_delta: float | None = Field(
        default=None, validation_alias=AliasChoices("claimed_delta", "claimedDelta", "自称差值")
    )


class VersionedPredictionRegistration(BaseModel):
    """新归因端登记信封：结构化模型输出 + 新旧契约对照凭据，缺一不可。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    result: StructuredPredictionResult
    credential: ContractComparisonCredential
    delivery_id: str | None = None


class IncompatibilityReason(BaseModel):
    code: str
    message: str
    field: str | None = None
    expected: Any = None
    actual: Any = None


class PendingMaterial(BaseModel):
    code: str
    label: str
    detail: str
    required: bool = True


class IncompatibilityReceipt(BaseModel):
    """可核对的不相容回执：持久化后可按 receipt_id 反查。"""

    model_config = ConfigDict(extra="allow")

    receipt_id: str
    kind: Literal["contract_incompatible"] = "contract_incompatible"
    ok: bool = False
    status: Literal["rejected", "suspended_pending_materials"] = "suspended_pending_materials"
    contract_version: str = CONTRACT_V2
    case_ref: str | None = None
    prediction_id: str | None = None
    entry_id: int | None = None
    reasons: list[IncompatibilityReason] = Field(default_factory=list)
    pending_materials: list[PendingMaterial] = Field(default_factory=list)
    checks: list[dict[str, Any]] = Field(default_factory=list)
    received_at: str
    raw_payload: dict[str, Any] = Field(default_factory=dict)
