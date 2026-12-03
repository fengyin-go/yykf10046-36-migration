"""预测登记契约的版本标识与字段映射。

迁移目标：把 ``POST /api/prediction`` 上自由字典（``values: dict``）承载的
预测登记，迁移为基于 Pydantic 2.14.3 的版本化模型结果契约。

- ``prediction.contract/v1``：旧归因端契约。核心分数字段 ``置信度`` 是**字符串**
  （如 ``"0.87"``、``"87%"``），其余字段保持自由字典原样落库。
- ``prediction.contract/v2``：新归因端契约。模型输出是结构化对象，分数为数值，
  并必须附带一份新旧预测契约对照凭据（``ContractComparisonCredential``）。

两个版本在同一套存储里并行签收，旧接口与旧查询响应永不破坏。
"""
from __future__ import annotations

CONTRACT_V1 = "prediction.contract/v1"
CONTRACT_V2 = "prediction.contract/v2"

#: 当前推荐的新归因端契约版本。
CURRENT_CONTRACT = CONTRACT_V2

#: 受支持的全部契约版本（构建期兼容校验与运行期路由共用）。
SUPPORTED_CONTRACTS: tuple[str, ...] = (CONTRACT_V1, CONTRACT_V2)

#: 新旧字段映射表版本；映射发生变化时必须升版并重新跑兼容校验。
MAPPING_VERSION = "prediction-field-mapping/1.0"

#: 归一化到 [0,1] 后分数对照允许的浮点误差。
SCORE_MATCH_TOLERANCE = 1e-4

#: 契约切换阶段（持久化在 SQLite ``contract_state`` 表，回滚不丢签收）。
PHASE_LEGACY = "legacy"
PHASE_VERSIONED = "versioned"
PHASES: tuple[str, ...] = (PHASE_LEGACY, PHASE_VERSIONED)

#: 旧契约核心字段 -> v2 结构化字段的对照映射（中文旧键 -> 英文新键）。
LEGACY_TO_V2_FIELDS: dict[str, str] = {
    "案例编号": "case_ref",
    "预测类别": "category",
    "置信度": "score",
    "模型版本": "model.version",
    "来源": "source",
}

#: v2 字段 -> 旧接口 LIST_FIELDS 的回写映射，保证旧查询/CSV/前端列仍可读。
V2_TO_LEGACY_FIELDS: dict[str, str] = {
    "case_ref": "案例编号",
    "category": "预测类别",
    "score_string": "置信度",
    "model_version": "模型版本",
    "source": "来源",
}

PENDING_STATUS = "挂起待补"
