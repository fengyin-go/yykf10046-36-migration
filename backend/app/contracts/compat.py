"""版本兼容校验：构建/上线闸门与运行期 ``GET /api/contract/compatibility`` 共用。

校验内容全部基于仓库内的 Pydantic 2.14.3 契约模型，不依赖外部服务：

1. 运行时 Pydantic 版本与锁定版本一致；
2. v1 旧契约能解析代表性旧报文，且字符串分数逐字保留；
3. v2 结构化契约能解析代表性新报文；
4. 旧核心字段 -> 新字段映射完整；
5. 一致的新旧对照凭据被核验通过（正向）；
6. 错误模型身份被核验拒绝并给出原因码（反向）；
7. 原 ``EntryPayload`` 自由字典入口仍然可解析（旧接口不破坏）。

``run_compatibility_check`` 返回结构化报告；任一检查失败则 ``ok=False``，
构建脚本据此以非零码退出，上线切换接口据此中止切版。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pydantic

from app.contracts.models import (
    ContractComparisonCredential,
    LegacyPredictionContract,
    StructuredPredictionResult,
    VersionedPredictionRegistration,
)
from app.contracts.verify import parse_registration_envelope, verify_registration
from app.contracts.versions import (
    CONTRACT_V1,
    CONTRACT_V2,
    LEGACY_TO_V2_FIELDS,
    MAPPING_VERSION,
    SUPPORTED_CONTRACTS,
)
from app.schemas import EntryPayload

PINNED_PYDANTIC = "2.14.3"

LEGACY_SAMPLE: dict[str, Any] = {
    "案例编号": "CASE-COMPAT-001",
    "预测类别": "账单逾期咨询",
    "置信度": "0.87",
    "模型版本": "legacy-string-scorer/1.0.0",
    "来源": "source-a-legacy-gateway",
    "请求编号": "OLD-COMPAT-001",
    "附注": "兼容校验样例",
}

V2_RESULT_SAMPLE: dict[str, Any] = {
    "contract": CONTRACT_V2,
    "prediction_id": "PRED-COMPAT-001",
    "case_ref": "CASE-COMPAT-001",
    "category": "账单逾期咨询",
    "score": 0.87,
    "score_scale": "ratio",
    "model": {"model_id": "attribution-text-cls", "model_version": "2.4.1"},
    "source": "source-b-structured",
    "request_id": "NEW-COMPAT-001",
}

V2_CREDENTIAL_SAMPLE: dict[str, Any] = {
    "credential_id": "CRED-COMPAT-001",
    "prediction_id": "PRED-COMPAT-001",
    "case_ref": "CASE-COMPAT-001",
    "legacy": {
        "case_ref": "CASE-COMPAT-001",
        "category": "账单逾期咨询",
        "score_raw": "0.87",
        "model_version": "legacy-string-scorer/1.0.0",
        "source": "source-a-legacy-gateway",
    },
    "structured": {
        "prediction_id": "PRED-COMPAT-001",
        "case_ref": "CASE-COMPAT-001",
        "category": "账单逾期咨询",
        "score": 0.87,
        "score_scale": "ratio",
        "model_id": "attribution-text-cls",
        "model_version": "2.4.1",
    },
    "issuer": "contract-migration-gateway",
    "claimed_verdict": "compatible",
}


def _check(checks: list[dict[str, Any]], name: str, ok: bool, detail: str) -> bool:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    return bool(ok)


def run_compatibility_check() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    _check(
        checks,
        "pydantic_version_pinned",
        pydantic.VERSION == PINNED_PYDANTIC,
        f"pydantic {pydantic.VERSION}（requirements 锁定 {PINNED_PYDANTIC}）",
    )

    legacy = LegacyPredictionContract.model_validate(LEGACY_SAMPLE)
    legacy_dump = legacy.model_dump()
    string_preserved = (
        isinstance(legacy_dump["score_raw"], str)
        and legacy_dump["score_raw"] == "0.87"
        and legacy.case_ref == "CASE-COMPAT-001"
    )
    _check(
        checks,
        "v1_legacy_string_score_preserved",
        string_preserved,
        f"旧字符串分数逐字保留：置信度={legacy_dump.get('score_raw')!r}（类型 {type(legacy_dump.get('score_raw')).__name__}）",
    )

    result = StructuredPredictionResult.model_validate(V2_RESULT_SAMPLE)
    v2_ok = result.score == 0.87 and result.model.model_id == "attribution-text-cls" and result.model.model_version == "2.4.1"
    _check(checks, "v2_structured_contract_valid", v2_ok,
           f"v2 模型输出校验通过：{result.model.model_id}@{result.model.model_version} score={result.score}")

    required_legacy_fields = ("案例编号", "预测类别", "置信度")
    mapping_ok = all(field in LEGACY_TO_V2_FIELDS for field in required_legacy_fields)
    _check(checks, "field_mapping_complete", mapping_ok,
           f"核心旧字段映射完整：{ {k: LEGACY_TO_V2_FIELDS[k] for k in required_legacy_fields} }（{MAPPING_VERSION}）")

    envelope = VersionedPredictionRegistration.model_validate(
        {"result": V2_RESULT_SAMPLE, "credential": V2_CREDENTIAL_SAMPLE}
    )
    good = verify_registration(envelope)
    _check(checks, "consistent_credential_accepted", good.accept,
           "一致的新旧对照凭据通过同一预测核验" if good.accept
           else "；".join(r.code for r in good.reasons))

    bad_result = {**V2_RESULT_SAMPLE, "prediction_id": "PRED-COMPAT-BAD",
                   "model": {"model_id": "unknown-attribution-model", "model_version": "0.0.0-wrong"}}
    bad_credential = {
        **V2_CREDENTIAL_SAMPLE,
        "credential_id": "CRED-COMPAT-BAD",
        "prediction_id": "PRED-COMPAT-BAD",
        "structured": {**V2_CREDENTIAL_SAMPLE["structured"], "prediction_id": "PRED-COMPAT-BAD"},
    }
    bad_envelope = parse_registration_envelope({"result": bad_result, "credential": bad_credential})
    bad = verify_registration(bad_envelope)
    bad_codes = {r.code for r in bad.reasons}
    negative_ok = (not bad.accept) and ("MODEL_NOT_REGISTERED" in bad_codes or "MODEL_IDENTITY_MISMATCH" in bad_codes)
    _check(checks, "wrong_model_identity_rejected", negative_ok,
           f"错误模型身份被拒绝，原因码：{sorted(bad_codes)}；待补材料 {len(bad.materials)} 项")

    legacy_entry = EntryPayload.model_validate({"values": LEGACY_SAMPLE, "remark": "原接口兼容"})
    old_entry_ok = legacy_entry.values.get("置信度") == "0.87"
    _check(checks, "original_entry_payload_still_accepted", old_entry_ok,
           "POST /api/prediction 的 {values: {...}} 自由字典入口仍可解析并保留旧字段")

    # 平铺/别名信封也能归一化（不同归因端键名习惯）。
    flat = parse_registration_envelope({**V2_RESULT_SAMPLE, "credential": V2_CREDENTIAL_SAMPLE})
    _check(checks, "tolerant_envelope_normalization", flat.result.prediction_id == "PRED-COMPAT-001",
           "平铺/嵌套与中英文别名信封均可归一化为版本化契约")

    ok = all(check["ok"] for check in checks)
    return {
        "ok": ok,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pydantic_version": pydantic.VERSION,
        "pinned_pydantic": PINNED_PYDANTIC,
        "contract_versions": list(SUPPORTED_CONTRACTS),
        "current_contract": CONTRACT_V2,
        "mapping_version": MAPPING_VERSION,
        "check_count": len(checks),
        "passed": sum(1 for c in checks if c["ok"]),
        "checks": checks,
    }


def main() -> int:
    report = run_compatibility_check()
    print("=" * 72)
    print("预测契约版本兼容校验（Pydantic %s）" % report["pydantic_version"])
    print("契约版本：%s；字段映射：%s" % ("、".join(report["contract_versions"]), report["mapping_version"]))
    print("-" * 72)
    for check in report["checks"]:
        mark = "PASS" if check["ok"] else "FAIL"
        print(f"[{mark}] {check['name']}: {check['detail']}")
    print("-" * 72)
    print(f"结果：{report['passed']}/{report['check_count']} 项通过；总体 ok={report['ok']}")
    print("=" * 72)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
