"""版本化预测契约包：v1 旧字符串契约、v2 结构化结果契约与对照核验。

导入本包不会触碰数据库（入库编排见 :mod:`app.contracts.intake`），
因此构建期兼容校验脚本可以在不启动服务、不创建运行库的情况下运行。
"""
from __future__ import annotations

from app.contracts.models import (
    ContractComparisonCredential,
    IncompatibilityReceipt,
    IncompatibilityReason,
    LegacyPredictionContract,
    ModelIdentity,
    PendingMaterial,
    StructuredPredictionResult,
    VersionedPredictionRegistration,
)
from app.contracts.versions import (
    CONTRACT_V1,
    CONTRACT_V2,
    CURRENT_CONTRACT,
    LEGACY_TO_V2_FIELDS,
    MAPPING_VERSION,
    PENDING_STATUS,
    SUPPORTED_CONTRACTS,
    V2_TO_LEGACY_FIELDS,
)

__all__ = [
    "CONTRACT_V1",
    "CONTRACT_V2",
    "CURRENT_CONTRACT",
    "LEGACY_TO_V2_FIELDS",
    "MAPPING_VERSION",
    "PENDING_STATUS",
    "SUPPORTED_CONTRACTS",
    "V2_TO_LEGACY_FIELDS",
    "ContractComparisonCredential",
    "IncompatibilityReceipt",
    "IncompatibilityReason",
    "LegacyPredictionContract",
    "ModelIdentity",
    "PendingMaterial",
    "StructuredPredictionResult",
    "VersionedPredictionRegistration",
]
