"""契约入库编排：旧单幂等签收、新版核验采纳/挂起、阶段切换、台账与对账。

路由层只做 HTTP 分派；所有业务判断（幂等、同一预测核验、材料挂起、阶段流转、
签收台账）都在这里完成。签收台账 ``contract_signoffs`` 与不相容回执
``contract_receipts`` 都落在原有 SQLite 库中，回滚契约阶段或代码后仍可核查
每个已签收请求的契约版本与原始回包。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.contracts.catalog import KNOWN_MODELS, catalog_dicts
from app.contracts.compat import run_compatibility_check
from app.contracts.models import IncompatibilityReceipt
from app.contracts.verify import (
    legacy_idempotency_key,
    new_receipt_id,
    new_signoff_id,
    parse_registration_envelope,
    verify_registration,
    v2_idempotency_key,
)
from app.contracts.versions import (
    CONTRACT_V1,
    CONTRACT_V2,
    PENDING_STATUS,
    PHASE_LEGACY,
    PHASE_VERSIONED,
)
from app.store import now_iso, store

#: 与 ``PredictionService.LIST_FIELDS`` 保持一致（旧查询/CSV/前端列依赖）。
PREDICTION_LIST_FIELDS = ["案例编号", "预测类别", "置信度", "模型版本", "登记编号", "负责人", "附注"]
PREDICTION_REQUIRED_FIELDS = ["案例编号", "预测类别", "置信度"]


@dataclass
class IntakeOutcome:
    status_code: int
    body: dict[str, Any]
    action_entry: dict[str, Any] | None = None
    kind: str = "accepted"  # accepted | replayed | rejected | invalid


# ---------------------------------------------------------------------------
# 契约阶段（切换 / 回滚 / 恢复）
# ---------------------------------------------------------------------------

def get_phase() -> str:
    return store.kv_get("phase", PHASE_VERSIONED)


def phase_state() -> dict[str, Any]:
    history = store.kv_get("phase_history", [])
    return {"phase": get_phase(), "history": history[-20:], "updated_at": store.kv_get("phase_updated_at")}


def _set_phase(phase: str, reason: str | None, actor: str) -> dict[str, Any]:
    previous = get_phase()
    history = store.kv_get("phase_history", [])
    history.append({
        "at": now_iso(),
        "from": previous,
        "to": phase,
        "reason": reason or "",
        "actor": actor,
    })
    store.kv_set("phase", phase)
    store.kv_set("phase_history", history[-50:])
    store.kv_set("phase_updated_at", now_iso())
    return phase_state()


def switch_to_versioned(reason: str | None = None, actor: str = "contract-operator") -> dict[str, Any]:
    """切换到版本化契约：先跑构建同款兼容闸门，失败则保持原阶段。"""
    report = run_compatibility_check()
    if not report["ok"]:
        return {
            "ok": False,
            "action": "switch",
            "phase": get_phase(),
            "message": "版本兼容校验未通过，切换中止，契约阶段保持不变",
            "report": report,
        }
    state = _set_phase(PHASE_VERSIONED, reason or "切换到 prediction.contract/v2", actor)
    return {
        "ok": True,
        "action": "switch",
        "phase": state["phase"],
        "state": state,
        "message": "版本兼容校验通过，预测登记已切换到版本化契约（v1 旧入口保持可用）",
        "report": {k: report[k] for k in ("ok", "passed", "check_count", "pydantic_version", "checks")},
    }


def rollback_to_legacy(reason: str | None = None, actor: str = "contract-operator") -> dict[str, Any]:
    """回退契约阶段到 legacy；已签收台账与回执原样保留。"""
    state = _set_phase(PHASE_LEGACY, reason or "出错后回退契约", actor)
    return {
        "ok": True,
        "action": "rollback",
        "phase": state["phase"],
        "state": state,
        "message": "契约阶段已回退到 legacy；历史签收的版本与原回包仍可通过 /api/contract/reconcile 与详情契约轨迹核查",
    }


def restore_versioned(reason: str | None = None, actor: str = "contract-operator") -> dict[str, Any]:
    """回退后恢复版本化阶段（同样先过兼容闸门）。"""
    result = switch_to_versioned(reason or "回退后恢复版本化契约", actor)
    result["action"] = "restore"
    if result.get("ok"):
        result["message"] = "兼容校验通过，契约阶段已恢复为 versioned；回退期间的签收与回执均可核查"
    return result


# ---------------------------------------------------------------------------
# 模型目录同步到 model 业务模块
# ---------------------------------------------------------------------------

_CATALOG_SYNCED = False


def sync_catalog_models() -> int:
    """把契约模型目录幂等写入 ``model`` 模块，返回新增条数。"""
    global _CATALOG_SYNCED
    if _CATALOG_SYNCED:
        return 0
    added = 0
    with store.edit("model"):
        rows = store.rows("model")
        existing_keys = {
            str(row.get("登记编号")) for row in rows
            if row.get("contract_catalog") or str(row.get("登记编号", "")).startswith("MODEL-")
        }
        next_id = max((int(row.get("id", 0)) for row in rows), default=0)
        for record in KNOWN_MODELS:
            row = record.as_model_row(next_id + 1)
            if row["登记编号"] in existing_keys:
                continue
            next_id += 1
            row["id"] = next_id
            rows.append(row)
            added += 1
    _CATALOG_SYNCED = True
    return added


def contract_info() -> dict[str, Any]:
    return {
        "app": "案例归因台",
        "current_contract": CONTRACT_V2,
        "supported_contracts": [CONTRACT_V1, CONTRACT_V2],
        "mapping_version": "prediction-field-mapping/1.0",
        "pydantic_required": "2.14.3",
        "phase": get_phase(),
        "catalog_models": catalog_dicts(),
        "endpoints": {
            "legacy_register": "POST /api/prediction  {\"values\": {\"案例编号\":..., \"预测类别\":..., \"置信度\": \"0.87\"}}",
            "legacy_detail": "GET /api/prediction/{id}",
            "versioned_register": "POST /api/prediction/v2  {\"result\": <结构化模型输出>, \"credential\": <新旧对照凭据>}",
            "generic_dispatch": "POST /api/prediction  {\"result\":..., \"credential\":...} 或 {\"values\": {\"result\":..., \"credential\":...}}",
            "compatibility": "GET /api/contract/compatibility",
            "phase": "GET /api/contract/phase",
            "switch": "POST /api/contract/switch",
            "rollback": "POST /api/contract/rollback",
            "restore": "POST /api/contract/restore",
            "receipt": "GET /api/contract/receipts/{receipt_id}",
            "pending_materials": "GET /api/contract/pending-materials",
            "case_trace": "GET /api/contract/cases/{case_ref}/trace",
            "reconcile": "GET /api/contract/reconcile",
            "entry_contract_trace": "GET /api/prediction/{entry_id}/contract",
        },
    }


# ---------------------------------------------------------------------------
# v1 旧格式登记（原接口，幂等）
# ---------------------------------------------------------------------------

def _missing_legacy(values: dict[str, Any]) -> list[str]:
    missing = []
    for field in PREDICTION_REQUIRED_FIELDS:
        value = values.get(field)
        if value is None or not str(value).strip():
            missing.append(field)
    return missing


def _legacy_source(values: dict[str, Any]) -> str | None:
    for key in ("来源", "收集渠道", "来源接口", "数据来源", "source"):
        if values.get(key):
            return str(values[key])
    return None


def _legacy_request_id(values: dict[str, Any]) -> str | None:
    for key in ("请求编号", "幂等键", "投递编号", "request_id", "idempotency_key", "delivery_id"):
        if values.get(key):
            return str(values[key])
    return None


def _legacy_replay(key: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    signoff = store.find_signoff_by_key(key)
    if signoff and signoff.get("entry_id"):
        entry = store.find("prediction", int(signoff["entry_id"]))
        if entry is not None:
            return entry, signoff
    for row in store.rows("prediction"):
        if row.get("idempotency_key") == key:
            return row, store.find_signoff_by_entry(int(row["id"])) or {}
    return None


def register_legacy(values: dict[str, Any]) -> IntakeOutcome:
    """原接口 ``POST /api/prediction`` 的旧格式签收，带重投幂等。"""
    missing = _missing_legacy(values)
    if missing:
        return IntakeOutcome(
            status_code=200,
            body={"ok": False, "message": f"缺少必填字段：{'、'.join(missing)}", "missing": missing},
            kind="invalid",
        )

    key = legacy_idempotency_key(values)
    replay = _legacy_replay(key)
    if replay is not None:
        entry, signoff = replay
        replay_entry = {**entry, "idempotent_replay": True}
        original = (signoff or {}).get("original_response") or {
            "ok": True,
            "message": "预测结果已登记",
            "entry": entry,
        }
        body = {**original, "ok": True, "idempotent_replay": True,
                "replayed_signoff_id": (signoff or {}).get("signoff_id")}
        return IntakeOutcome(200, body, action_entry=replay_entry, kind="replayed")

    phase = get_phase()
    signoff_id = new_signoff_id()
    source = _legacy_source(values)
    request_id = _legacy_request_id(values)
    case_ref = str(values.get("案例编号") or values.get("case_ref") or "")

    late_replay: dict[str, Any] | None = None
    with store.edit("prediction"):
        rows = store.rows("prediction")
        # 事务内再查一次幂等键，兜住“首次签收尚未提交/并发重投”的窄窗口。
        existing = next((row for row in rows if row.get("idempotency_key") == key), None)
        if existing is not None:
            late_replay = existing
        else:
            entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
            entry.update({field: values.get(field) for field in PREDICTION_LIST_FIELDS})
            entry["status"] = "草稿"
            entry["pending"] = True
            entry["abnormal"] = False
            # 契约溯源元数据（旧列字段保持原样，额外键不影响原查询响应）。
            entry.update({
                "contract_version": CONTRACT_V1,
                "契约版本": CONTRACT_V1,
                "contract_label": "旧字符串分数契约",
                "来源": source,
                "来源接口": source,
                "request_id": request_id,
                "idempotency_key": key,
                "signoff_id": signoff_id,
                "adoption": "原接口登记：v1 自由字典与字符串分数逐字保留",
                "registered_at": now_iso(),
            })
            rows.append(entry)

    if late_replay is not None:
        signoff = store.find_signoff_by_entry(int(late_replay["id"])) or {}
        replay_entry = {**late_replay, "idempotent_replay": True}
        original = signoff.get("original_response") or {
            "ok": True, "message": "预测结果已登记", "entry": late_replay,
        }
        body = {**original, "ok": True, "idempotent_replay": True,
                "replayed_signoff_id": signoff.get("signoff_id")}
        return IntakeOutcome(200, body, action_entry=replay_entry, kind="replayed")

    response_body = {
        "ok": True,
        "message": "预测结果已登记",
        "entry": entry,
        "contract_version": CONTRACT_V1,
        "signoff_id": signoff_id,
        "idempotent_replay": False,
    }
    store.insert_signoff({
        "signoff_id": signoff_id,
        "created_at": entry["registered_at"],
        "contract_version": CONTRACT_V1,
        "phase": phase,
        "module": "prediction",
        "entry_id": entry["id"],
        "case_ref": case_ref,
        "source": source,
        "request_id": request_id,
        "idempotency_key": key,
        "credential_id": None,
        "outcome": "accepted",
        "raw_request": {"values": values},
        "original_response": response_body,
    })
    return IntakeOutcome(200, response_body, action_entry=entry, kind="accepted")


# ---------------------------------------------------------------------------
# v2 版本化结构化登记（核验 -> 采纳 / 挂起待补）
# ---------------------------------------------------------------------------

def _build_receipt(*, receipt_id: str, raw: dict[str, Any], registration, outcome, entry_id: int | None,
                   key: str) -> dict[str, Any]:
    receipt = IncompatibilityReceipt(
        receipt_id=receipt_id,
        case_ref=registration.result.case_ref if registration else None,
        prediction_id=registration.result.prediction_id if registration else None,
        entry_id=entry_id,
        reasons=outcome.reasons,
        pending_materials=outcome.materials,
        checks=outcome.checks,
        received_at=now_iso(),
        raw_payload=raw,
        idempotency_key=key,
        message="新版预测契约不相容：模型身份/分数/类别未通过同一预测核验，已挂起待补",
    )
    return receipt.model_dump(mode="json")


def register_envelope_dict(raw: Any) -> IntakeOutcome:
    """处理一份新版登记（标准信封或宽容别名/平铺形状）。"""
    try:
        registration = parse_registration_envelope(raw)
    except (ValueError, ValidationError) as exc:
        detail = exc.errors() if isinstance(exc, ValidationError) else [{"msg": str(exc)}]
        body = {
            "ok": False,
            "error": "contract_validation_failed",
            "message": "版本化契约报文不符合 Pydantic 模型，缺少结构化模型输出或对照凭据",
            "detail": detail,
        }
        return IntakeOutcome(422, body, kind="invalid")

    key = v2_idempotency_key(registration)

    # 重投：已签收的新单直接对出原回包；已拒单对出原回执。
    signoff = store.find_signoff_by_key(key)
    if signoff and signoff.get("outcome") == "accepted":
        entry = store.find("prediction", int(signoff["entry_id"])) if signoff.get("entry_id") else None
        body = {**signoff["original_response"], "ok": True, "idempotent_replay": True,
                "replayed_signoff_id": signoff["signoff_id"]}
        action_entry = {**(entry or {}), "idempotent_replay": True} if entry else body.get("entry")
        return IntakeOutcome(200, body, action_entry=action_entry, kind="replayed")

    prior_receipt = store.find_receipt_by_key(key)
    if prior_receipt is not None:
        return IntakeOutcome(409, prior_receipt, action_entry=prior_receipt, kind="replayed")

    outcome = verify_registration(registration)
    phase = get_phase()
    r = registration.result
    c = registration.credential

    if not outcome.accept:
        receipt_id = new_receipt_id()
        materials_dump = [m.model_dump() for m in outcome.materials]
        reasons_dump = [reason.model_dump() for reason in outcome.reasons]
        with store.edit("prediction"):
            rows = store.rows("prediction")
            suspended = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
            suspended.update({
                "案例编号": r.case_ref or c.case_ref,
                "预测类别": r.category or c.legacy.category,
                "置信度": c.legacy.score_raw if c.legacy.score_raw else str(r.score),
                "模型版本": f"{r.model.model_id}@{r.model.model_version}",
                "登记编号": r.request_id or f"PRED-REJECT-{receipt_id[:8]}",
                "负责人": None,
                "附注": "契约不相容挂起：" + "；".join(sorted({x.code for x in outcome.reasons})),
                "status": PENDING_STATUS,
                "pending": True,
                "abnormal": True,
                "contract_version": CONTRACT_V2,
                "契约版本": CONTRACT_V2,
                "contract_label": "版本化结构化结果契约（未通过核验）",
                "来源": r.source or c.legacy.source,
                "来源接口": r.source,
                "model_id": r.model.model_id,
                "model_version": r.model.model_version,
                "prediction_id": r.prediction_id,
                "credential_id": c.credential_id,
                "request_id": r.request_id,
                "idempotency_key": key,
                "receipt_id": receipt_id,
                "待补材料": materials_dump,
                "rejection_reasons": reasons_dump,
                "挂起原因": [f"{x.code}: {x.message}" for x in outcome.reasons],
                "registered_at": now_iso(),
            })
            rows.append(suspended)

        receipt = _build_receipt(
            receipt_id=receipt_id, raw=raw if isinstance(raw, dict) else {"raw": str(raw)},
            registration=registration, outcome=outcome, entry_id=suspended["id"], key=key,
        )
        store.insert_receipt(receipt)
        action_entry = {**suspended, "receipt": receipt}
        return IntakeOutcome(409, receipt, action_entry=action_entry, kind="rejected")

    # 核验通过：按对照凭据采用真实模型结果，回写旧列以保持原查询/界面可读。
    signoff_id = new_signoff_id()
    score_string = c.legacy.score_raw  # 凭据携带的旧字符串分数：新旧契约的桥梁
    with store.edit("prediction"):
        rows = store.rows("prediction")
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({
            "案例编号": r.case_ref,
            "预测类别": r.category,
            "置信度": score_string,
            "模型版本": f"{r.model.model_id}@{r.model.model_version}",
            "登记编号": r.request_id or f"PRED-V2-{r.prediction_id}",
            "负责人": None,
            "附注": f"v2 结构化结果已采纳；prediction_id={r.prediction_id}；credential={c.credential_id}",
            "status": "草稿",
            "pending": True,
            "abnormal": False,
            "contract_version": CONTRACT_V2,
            "契约版本": CONTRACT_V2,
            "contract_label": "版本化结构化结果契约（核验通过）",
            "来源": r.source or c.legacy.source,
            "来源接口": r.source,
            "model_id": r.model.model_id,
            "model_version": r.model.model_version,
            "model_name": r.model.model_name,
            "prediction_id": r.prediction_id,
            "credential_id": c.credential_id,
            "request_id": r.request_id,
            "idempotency_key": key,
            "signoff_id": signoff_id,
            "score_normalized": outcome.normalized["result_score_normalized"],
            "adoption": "依据新旧预测契约对照凭据采纳真实模型结果（模型身份/分数/类别同一预测核验通过）",
            "verification": {
                "consistent": True,
                "normalized": outcome.normalized,
                "checks": outcome.checks,
            },
            "registered_at": now_iso(),
        })
        rows.append(entry)

    response_body = {
        "ok": True,
        "message": "新版结构化预测已采纳并签收：模型身份、分数、类别验证属于同一预测，新旧契约对照一致",
        "entry": entry,
        "contract_version": CONTRACT_V2,
        "signoff_id": signoff_id,
        "credential_id": c.credential_id,
        "verification": {"consistent": True, **outcome.normalized, "checks": outcome.checks},
        "idempotent_replay": False,
    }
    store.insert_signoff({
        "signoff_id": signoff_id,
        "created_at": entry["registered_at"],
        "contract_version": CONTRACT_V2,
        "phase": phase,
        "module": "prediction",
        "entry_id": entry["id"],
        "case_ref": r.case_ref,
        "source": r.source or c.legacy.source,
        "request_id": r.request_id,
        "idempotency_key": key,
        "credential_id": c.credential_id,
        "outcome": "accepted",
        "raw_request": raw if isinstance(raw, dict) else {"raw": str(raw)},
        "original_response": response_body,
    })
    return IntakeOutcome(200, response_body, action_entry=entry, kind="accepted")


# ---------------------------------------------------------------------------
# 核查 / 对账 / 案例轨迹
# ---------------------------------------------------------------------------

def list_receipts(case_ref: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
    return store.list_receipts(case_ref=case_ref, status=status)


def get_receipt(receipt_id: str) -> dict[str, Any] | None:
    return store.get_receipt(receipt_id)


def pending_materials(case_ref: str | None = None) -> dict[str, Any]:
    receipts = store.list_receipts(case_ref=case_ref)
    suspended_rows = [
        row for row in store.rows("prediction")
        if row.get("status") == PENDING_STATUS and (not case_ref or str(row.get("案例编号")) == case_ref)
    ]
    items = []
    for receipt in receipts:
        items.append({
            "receipt_id": receipt.get("receipt_id"),
            "case_ref": receipt.get("case_ref"),
            "prediction_id": receipt.get("prediction_id"),
            "entry_id": receipt.get("entry_id"),
            "status": receipt.get("status"),
            "received_at": receipt.get("received_at"),
            "reasons": receipt.get("reasons", []),
            "pending_materials": receipt.get("pending_materials", []),
        })
    for row in suspended_rows:
        if any(item["entry_id"] == row.get("id") for item in items):
            continue
        items.append({
            "receipt_id": row.get("receipt_id"),
            "case_ref": row.get("案例编号"),
            "prediction_id": row.get("prediction_id"),
            "entry_id": row.get("id"),
            "status": PENDING_STATUS,
            "received_at": row.get("registered_at"),
            "reasons": row.get("rejection_reasons", []),
            "pending_materials": row.get("待补材料", []),
        })
    return {"total": len(items), "items": items}


def reconcile(*, phase: str | None = None, contract_version: str | None = None,
              case_ref: str | None = None) -> dict[str, Any]:
    signoffs = store.list_signoffs(phase=phase, contract_version=contract_version, case_ref=case_ref)
    groups: dict[str, list[dict[str, Any]]] = {}
    for signoff in signoffs:
        if signoff.get("outcome") != "accepted":
            continue
        groups.setdefault(signoff["contract_version"], []).append({
            "signoff_id": signoff["signoff_id"],
            "created_at": signoff["created_at"],
            "phase": signoff["phase"],
            "entry_id": signoff["entry_id"],
            "case_ref": signoff["case_ref"],
            "source": signoff["source"],
            "request_id": signoff["request_id"],
            "credential_id": signoff["credential_id"],
            "idempotency_key": signoff["idempotency_key"],
            "contract_version": signoff["contract_version"],
            "original_request": signoff["raw_request"],
            "original_response": signoff["original_response"],
        })
    return {
        "generated_at": now_iso(),
        "phase_filter": phase,
        "contract_version_filter": contract_version,
        "case_ref_filter": case_ref,
        "total_accepted": sum(len(items) for items in groups.values()),
        "groups": [
            {"contract_version": version, "count": len(items), "accepted": items}
            for version, items in sorted(groups.items())
        ],
        "receipt_total": len(store.list_receipts(case_ref=case_ref)),
    }


def case_trace(case_ref: str) -> dict[str, Any]:
    case_row = next(
        (row for row in store.rows("case")
         if str(row.get("登记编号")) == case_ref or str(row.get("id")) == case_ref),
        None,
    )
    predictions = [row for row in store.rows("prediction") if str(row.get("案例编号")) == case_ref]
    signoffs = store.list_signoffs(case_ref=case_ref)
    receipts = store.list_receipts(case_ref=case_ref)
    return {
        "case_ref": case_ref,
        "case": case_row,
        "predictions": [
            {
                "id": row.get("id"),
                "status": row.get("status"),
                "pending": row.get("pending"),
                "abnormal": row.get("abnormal"),
                "来源": row.get("来源"),
                "来源接口": row.get("来源接口"),
                "contract_version": row.get("contract_version"),
                "预测类别": row.get("预测类别"),
                "置信度": row.get("置信度"),
                "模型版本": row.get("模型版本"),
                "prediction_id": row.get("prediction_id"),
                "credential_id": row.get("credential_id"),
                "receipt_id": row.get("receipt_id"),
                "待补材料": row.get("待补材料"),
                "adoption": row.get("adoption"),
                "registered_at": row.get("registered_at"),
            }
            for row in predictions
        ],
        "signoffs": [
            {
                "signoff_id": s["signoff_id"],
                "contract_version": s["contract_version"],
                "phase": s["phase"],
                "entry_id": s["entry_id"],
                "source": s["source"],
                "created_at": s["created_at"],
                "outcome": s["outcome"],
            }
            for s in signoffs
        ],
        "receipts": [
            {
                "receipt_id": r.get("receipt_id"),
                "status": r.get("status"),
                "reasons": [x.get("code") for x in r.get("reasons", [])],
                "received_at": r.get("received_at"),
            }
            for r in receipts
        ],
    }


def entry_contract_trace(entry_id: int) -> dict[str, Any] | None:
    entry = store.find("prediction", entry_id)
    if entry is None:
        return None
    signoff = store.find_signoff_by_entry(entry_id)
    receipt = store.get_receipt(entry["receipt_id"]) if entry.get("receipt_id") else None
    return {
        "entry_id": entry_id,
        "contract_version": entry.get("contract_version", "legacy-seed"),
        "契约版本": entry.get("契约版本", entry.get("contract_version", "legacy-seed")),
        "status": entry.get("status"),
        "source": entry.get("来源"),
        "idempotency_key": entry.get("idempotency_key"),
        "signoff": (
            {
                "signoff_id": signoff["signoff_id"],
                "created_at": signoff["created_at"],
                "contract_version": signoff["contract_version"],
                "phase_at_acceptance": signoff["phase"],
                "outcome": signoff["outcome"],
                "case_ref": signoff.get("case_ref"),
                "source": signoff.get("source"),
                "request_id": signoff.get("request_id"),
                "idempotency_key": signoff.get("idempotency_key"),
                "credential_id": signoff.get("credential_id"),
                "raw_request": signoff["raw_request"],
                "original_response": signoff["original_response"],
            }
            if signoff else None
        ),
        "receipt": receipt,
        "verification": entry.get("verification"),
        "pending_materials": entry.get("待补材料"),
        "note": None if signoff or entry.get("contract_version") else "迁移前存量记录：按原接口字段读取，无契约签收台账",
    }
