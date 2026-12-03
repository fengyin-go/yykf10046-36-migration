"""契约对照与一致性核验：纯函数层，不接触数据库，便于构建期校验和单测。

核心承诺：新版输出被采纳时，**模型身份、分数、类别必须处于同一个预测**——
``result.prediction_id`` 与凭据 ``prediction_id`` 三方（result / credential 顶层 /
credential.structured）一致，且凭据两侧快照与模型输出逐项对得上，模型身份还必须
在模型目录中登记。任何一项不成立都返回原因码，由入库层生成不相容回执与待补材料。
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.contracts.catalog import find_model
from app.contracts.models import (
    ContractComparisonCredential,
    IncompatibilityReason,
    PendingMaterial,
    StructuredPredictionResult,
    VersionedPredictionRegistration,
)
from app.contracts.versions import (
    SCORE_MATCH_TOLERANCE,
    CONTRACT_V2,
)

#: 原因码 -> 待补材料（被拒单挂起时展示给归因端）。
MATERIAL_BY_CODE: dict[str, tuple[str, str, str]] = {
    "PREDICTION_IDENTITY_LINK": (
        "PREDICTION_LINK_PROOF",
        "同一预测关联凭据",
        "请补传 prediction_id，使模型身份、分数、类别与新旧对照凭据指向同一次预测。",
    ),
    "MODEL_IDENTITY_MISMATCH": (
        "MODEL_IDENTITY_PROOF",
        "模型身份一致性材料",
        "模型输出与对照凭据记录的模型身份不一致，请补传同一预测运行的模型身份凭据。",
    ),
    "MODEL_NOT_REGISTERED": (
        "MODEL_IDENTITY_PROOF",
        "模型身份注册证明",
        "模型身份未在模型版本目录登记，请补传已登记的 model_id 与 model_version 或注册证明。",
    ),
    "MODEL_VERSION_DEPRECATED": (
        "MODEL_IDENTITY_PROOF",
        "模型版本有效性说明",
        "该模型版本已标记为 deprecated，请确认是否仍允许签收或补传生效说明。",
    ),
    "SCORE_MISMATCH": (
        "SCORE_LINEAGE_PROOF",
        "分数溯源材料",
        "新旧契约分数对照不一致，请补传分数与模型运行记录的关联证明。",
    ),
    "LEGACY_SCORE_UNPARSEABLE": (
        "LEGACY_SCORE_FORMAT",
        "旧格式分数字段",
        "旧字符串分数无法解析为数值，请使用如 \"0.87\" 或 \"87%\" 的字符串分数。",
    ),
    "CATEGORY_MISMATCH": (
        "CATEGORY_LINEAGE_PROOF",
        "类别一致性材料",
        "模型类别与新旧对照类别不一致，请补传类别映射确认材料。",
    ),
    "CASE_REF_MISMATCH": (
        "CASE_REF_PROOF",
        "案例编号核对材料",
        "案例编号在模型输出与对照凭据之间不一致，请核对同一案例的投递关系。",
    ),
    "CREDENTIAL_SHAPE_INVALID": (
        "CONTRACT_CREDENTIAL_SUPPLEMENT",
        "契约对照凭据补件",
        "新旧预测契约对照凭据字段不完整或不符合 Pydantic 契约，请补正后重新登记。",
    ),
}

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


class ScoreParseError(ValueError):
    """旧字符串分数无法解析。"""


def normalize_score(value: float, scale: str = "ratio") -> float:
    """把任意尺度的分数归一化到 [0,1]。

    - ``scale='percent'`` 或数值 > 1 时按百分制除以 100；
    - ``scale='ratio'`` 且数值 <= 1 时视为概率比值。
    """
    score = float(value)
    if scale == "percent" or score > 1.0:
        return score / 100.0
    return score


def parse_legacy_score(raw: Any) -> tuple[float, str]:
    """解析 v1 字符串分数，返回 ``(归一化[0,1]分数, 推断尺度)``，并保留原始字符串。"""
    if raw is None:
        raise ScoreParseError("空分数")
    text = str(raw).strip()
    if not text:
        raise ScoreParseError("空字符串分数")
    is_percent = "%" in text
    match = _NUMBER_RE.search(text.replace(",", ""))
    if not match:
        raise ScoreParseError(f"无法从 {text!r} 解析数值分数")
    number = float(match.group(0))
    if is_percent or number > 1.0:
        return number / 100.0, "percent"
    return number, "ratio"


def _norm_text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value if value is not None else "")).casefold()


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def legacy_idempotency_key(values: dict[str, Any]) -> str:
    """旧单重投幂等键：优先用客户端请求编号，否则按核心字段+来源规范化哈希。"""
    for key in ("请求编号", "幂等键", "投递编号", "request_id", "idempotency_key", "delivery_id"):
        explicit = values.get(key)
        if explicit not in (None, ""):
            return f"v1:req:{str(explicit).strip()}"
    core = {
        "case_ref": values.get("案例编号", values.get("case_ref", "")),
        "category": values.get("预测类别", values.get("category", "")),
        "score_raw": str(values.get("置信度", values.get("score", ""))),
        "model_version": values.get("模型版本", values.get("model_version", "")),
        "source": values.get("来源", values.get("收集渠道", values.get("来源接口", ""))),
    }
    digest = hashlib.sha256(canonical_json(core).encode("utf-8")).hexdigest()[:16]
    return f"v1:canon:{digest}"


def v2_idempotency_key(registration: VersionedPredictionRegistration) -> str:
    """新单幂等键：优先投递编号，否则用同一次预测的 ``prediction_id``。"""
    request_id = registration.result.request_id or registration.delivery_id
    if request_id:
        return f"v2:req:{request_id.strip()}"
    return f"v2:pred:{registration.result.prediction_id.strip()}"


#: 容忍的信封/字段别名，覆盖不同归因端的键名习惯。
_RESULT_KEYS = (
    "result", "model_output", "modelOutput", "prediction_result", "predictionResult",
    "prediction_output", "predictionOutput", "structured_result", "structuredResult",
    "structured_output", "structuredOutput", "模型结果", "结构化结果", "模型输出",
)
_CREDENTIAL_KEYS = (
    "credential", "comparison_credential", "comparisonCredential",
    "mapping_credential", "mappingCredential", "contract_credential", "contractCredential",
    "comparison", "mapping", "对照凭据", "契约对照凭据", "新旧对照凭据",
    "新旧预测契约对照凭据",
)


def _pick(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def parse_registration_envelope(raw: Any) -> VersionedPredictionRegistration:
    """把多种信封形状归一化为 :class:`VersionedPredictionRegistration`。

    支持：标准 ``{result, credential}``；中文键；或把结构化结果字段与
    ``credential`` 平铺在同一层（旧 ``{values: {...}}`` 里也可以这样装）。
    """
    if not isinstance(raw, dict):
        raise ValueError("登记信封必须是 JSON 对象")
    result_raw = _pick(raw, _RESULT_KEYS)
    credential_raw = _pick(raw, _CREDENTIAL_KEYS)

    # 凭据可能内嵌在 result 对象里（result.credential / result.对照凭据）。
    if credential_raw is None and isinstance(result_raw, dict):
        embedded = result_raw.get("credential") or result_raw.get("对照凭据")
        if isinstance(embedded, dict):
            credential_raw = embedded
            result_raw = {k: v for k, v in result_raw.items() if k not in ("credential", "对照凭据")}

    # 没有显式 result 键：顶层除凭据/信封键之外的字段即平铺的结构化结果。
    if result_raw is None:
        result_raw = {
            key: value for key, value in raw.items()
            if key not in _CREDENTIAL_KEYS and key not in ("result", "模型结果", "结构化结果", "模型输出")
        }

    if not isinstance(result_raw, dict) or not result_raw:
        raise ValueError("登记信封缺少结构化模型输出（result）")
    if not isinstance(credential_raw, dict):
        raise ValueError("登记信封缺少新旧预测契约对照凭据（credential）")

    delivery_id = raw.get("delivery_id") or (result_raw.get("delivery_id") if isinstance(result_raw, dict) else None)
    return VersionedPredictionRegistration.model_validate(
        {"result": result_raw, "credential": credential_raw, "delivery_id": delivery_id}
    )


@dataclass
class VerificationOutcome:
    accept: bool
    reasons: list[IncompatibilityReason] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    normalized: dict[str, Any] = field(default_factory=dict)
    materials: list[PendingMaterial] = field(default_factory=list)


def _check(checks: list[dict[str, Any]], code: str, name: str, ok: bool, detail: str, **extra: Any) -> bool:
    checks.append({"code": code, "name": name, "ok": bool(ok), "detail": detail, **extra})
    return bool(ok)


def verify_registration(registration: VersionedPredictionRegistration) -> VerificationOutcome:
    """独立复核一份新版登记：同一预测三要素一致性 + 目录身份 + 新旧分数/类别对照。"""
    result: StructuredPredictionResult = registration.result
    cred: ContractComparisonCredential = registration.credential
    checks: list[dict[str, Any]] = []
    reasons: list[IncompatibilityReason] = []

    def fail(code: str, message: str, field_name: str | None = None, expected: Any = None, actual: Any = None) -> None:
        reasons.append(IncompatibilityReason(code=code, message=message, field=field_name, expected=expected, actual=actual))
        _check(checks, code, code, False, message, expected=expected, actual=actual)

    # 1) prediction_id 把 result / 凭据顶层 / 凭据 structured 侧绑成同一预测。
    link_ok = result.prediction_id == cred.prediction_id == cred.structured.prediction_id
    _check(
        checks,
        "PREDICTION_IDENTITY_LINK",
        "模型输出、对照凭据与凭据结构化侧共享同一 prediction_id",
        link_ok,
        f"result={result.prediction_id!r}, credential={cred.prediction_id!r}, "
        f"credential.structured={cred.structured.prediction_id!r}",
    )
    if not link_ok:
        fail(
            "PREDICTION_IDENTITY_LINK",
            "模型身份、分数、类别未能关联到同一个预测（prediction_id 不一致）",
            "prediction_id",
            cred.prediction_id,
            result.prediction_id,
        )

    # 2) 案例编号四处一致。
    case_values = {result.case_ref, cred.case_ref, cred.legacy.case_ref, cred.structured.case_ref}
    case_ok = len({_norm_text(v) for v in case_values}) == 1
    _check(checks, "CASE_REF_MATCH", "案例编号在模型输出与对照凭据两侧一致", case_ok,
           f"values={sorted(case_values)}")
    if not case_ok:
        fail("CASE_REF_MISMATCH", "案例编号在模型输出与对照凭据之间不一致", "case_ref",
             cred.case_ref, result.case_ref)

    # 3) 类别一致（空白/大小写归一后比较，原始值仍保留）。
    category_values = [result.category, cred.legacy.category, cred.structured.category]
    category_ok = len({_norm_text(v) for v in category_values}) == 1
    _check(checks, "CATEGORY_MATCH", "预测类别在模型输出与新旧对照中一致", category_ok,
           f"values={category_values}")
    if not category_ok:
        fail("CATEGORY_MISMATCH", "模型类别与新旧预测契约对照的类别不一致", "category",
             cred.legacy.category, result.category)

    # 4) 模型身份：result 与凭据 structured 侧一致，且在目录中登记。
    identity_same = (
        result.model.model_id.strip() == cred.structured.model_id.strip()
        and result.model.model_version.strip() == cred.structured.model_version.strip()
    )
    _check(
        checks,
        "MODEL_IDENTITY_LINK",
        "模型身份在模型输出与对照凭据之间一致",
        identity_same,
        f"result={result.model.model_id}@{result.model.model_version}; "
        f"credential={cred.structured.model_id}@{cred.structured.model_version}",
    )
    if not identity_same:
        fail(
            "MODEL_IDENTITY_MISMATCH",
            "模型身份与对照凭据记录的身份不是同一个模型",
            "model",
            f"{cred.structured.model_id}@{cred.structured.model_version}",
            f"{result.model.model_id}@{result.model.model_version}",
        )

    catalog_record = find_model(result.model.model_id, result.model.model_version)
    registered = catalog_record is not None
    _check(
        checks,
        "MODEL_REGISTERED",
        "模型身份存在于模型版本目录",
        registered,
        f"{result.model.model_id}@{result.model.model_version}",
    )
    if not registered:
        fail(
            "MODEL_NOT_REGISTERED",
            "错误/未登记的模型身份：该 model_id+model_version 不在模型目录中",
            "model",
            "已登记身份见 /api/contract/info",
            f"{result.model.model_id}@{result.model.model_version}",
        )
    elif catalog_record.status != "active":
        _check(checks, "MODEL_VERSION_DEPRECATED", "模型版本状态为 deprecated", False,
               f"{catalog_record.key} status={catalog_record.status}（警告，不阻止签收）")

    # 5) 分数三方对照：v2 result 数值、凭据 structured 数值、凭据 legacy 字符串解析值。
    result_norm = normalize_score(result.score, result.score_scale)
    cred_struct_norm = normalize_score(cred.structured.score, cred.structured.score_scale)
    legacy_norm: float | None = None
    legacy_scale: str | None = None
    score_parse_ok = True
    try:
        legacy_norm, legacy_scale = parse_legacy_score(cred.legacy.score_raw)
    except ScoreParseError as exc:
        score_parse_ok = False
        fail("LEGACY_SCORE_UNPARSEABLE", str(exc), "credential.legacy.score_raw",
             "可解析字符串分数", cred.legacy.score_raw)

    score_consistent = score_parse_ok and (
        abs(result_norm - cred_struct_norm) <= SCORE_MATCH_TOLERANCE
        and abs(result_norm - legacy_norm) <= SCORE_MATCH_TOLERANCE  # type: ignore[operator]
    )
    _check(
        checks,
        "SCORE_CONSISTENT",
        "分数在结构化输出、凭据新侧与旧字符串之间归一化后一致",
        score_consistent,
        f"result={result.score}({result.score_scale})->{result_norm:.6f}; "
        f"cred_v2={cred.structured.score}({cred.structured.score_scale})->{cred_struct_norm:.6f}; "
        f"legacy_raw={cred.legacy.score_raw!r}->{legacy_norm if legacy_norm is None else round(legacy_norm, 6)}",
    )
    if score_parse_ok and not score_consistent:
        fail(
            "SCORE_MISMATCH",
            "新旧预测契约对照分数不一致（归一化后超出容差）",
            "score",
            f"legacy={cred.legacy.score_raw} / credential_v2={cred.structured.score}",
            f"result={result.score}({result.score_scale})",
        )

    # 6) 凭据自称结论只作记录，服务端结论以上面的独立复核为准。
    recomputed = "compatible" if not reasons else "incompatible"
    _check(
        checks,
        "CREDENTIAL_CLAIM_RECHECKED",
        "已独立重算凭据对照结论（不采信自称）",
        True,
        f"claimed={cred.claimed_verdict!r}, recomputed={recomputed}",
    )

    materials: list[PendingMaterial] = []
    seen_codes: set[str] = set()
    for reason in reasons:
        if reason.code in seen_codes:
            continue
        seen_codes.add(reason.code)
        code, label, detail = MATERIAL_BY_CODE.get(
            reason.code,
            ("CONTRACT_CREDENTIAL_SUPPLEMENT", "契约对照凭据补件", "请补全新旧预测契约对照凭据后重新登记。"),
        )
        materials.append(PendingMaterial(code=code, label=label, detail=detail))

    return VerificationOutcome(
        accept=not reasons,
        reasons=reasons,
        checks=checks,
        materials=materials,
        normalized={
            "result_score_normalized": round(result_norm, 6),
            "credential_score_normalized": round(cred_struct_norm, 6),
            "legacy_score_normalized": None if legacy_norm is None else round(legacy_norm, 6),
            "legacy_score_scale": legacy_scale,
            "recomputed_verdict": recomputed,
        },
    )


def new_receipt_id() -> str:
    return f"RCP-{uuid.uuid4().hex[:12].upper()}"


def new_signoff_id() -> str:
    return f"SIGN-{uuid.uuid4().hex[:12].upper()}"
