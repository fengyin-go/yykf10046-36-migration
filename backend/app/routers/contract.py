"""版本化预测契约路由：新归因端登记、不相容回执、阶段切换/回滚、对账与核查。

路由在 ``app.routers`` 汇总时先于通用资源路由注册，因此
``POST /api/prediction/v2`` 等两段式路径不会被 ``/api/{module}/{entry_id}``
（entry_id 为 int）抢先按 422 拦截。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.contracts import intake
from app.contracts.compat import run_compatibility_check

router = APIRouter(tags=["预测契约迁移"])


def _json(status_code: int, body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=body)


@router.get("/api/contract/info")
def contract_info() -> dict[str, Any]:
    """契约版本、目录模型与全部端点说明（供新归因端对接与自动发现）。"""
    return intake.contract_info()


@router.get("/api/contract/compatibility")
def compatibility_report() -> dict[str, Any]:
    """运行版本兼容校验（与构建脚本 ``scripts/check_contract_compat.py`` 同源）。"""
    return run_compatibility_check()


@router.post("/api/contract/compatibility")
async def compatibility_report_post() -> dict[str, Any]:
    return run_compatibility_check()


@router.get("/api/contract/phase")
def get_phase() -> dict[str, Any]:
    return intake.phase_state()


@router.post("/api/contract/phase")
async def set_phase(request: Request) -> JSONResponse:
    body = await request.json()
    phase = str(body.get("phase") or "").strip()
    reason = body.get("reason")
    actor = body.get("actor") or "contract-operator"
    if phase == "versioned":
        result = intake.switch_to_versioned(reason=reason, actor=actor)
        return _json(200 if result.get("ok") else 409, result)
    if phase == "legacy":
        return _json(200, intake.rollback_to_legacy(reason=reason, actor=actor))
    return _json(422, {"ok": False, "message": "phase 只能是 legacy 或 versioned"})


@router.post("/api/contract/switch")
async def switch_contract(request: Request) -> JSONResponse:
    body = await _safe_json(request)
    result = intake.switch_to_versioned(reason=body.get("reason"), actor=body.get("actor") or "contract-operator")
    return _json(200 if result.get("ok") else 409, result)


@router.post("/api/contract/rollback")
async def rollback_contract(request: Request) -> dict[str, Any]:
    body = await _safe_json(request)
    return intake.rollback_to_legacy(reason=body.get("reason"), actor=body.get("actor") or "contract-operator")


@router.post("/api/contract/restore")
async def restore_contract(request: Request) -> JSONResponse:
    body = await _safe_json(request)
    result = intake.restore_versioned(reason=body.get("reason"), actor=body.get("actor") or "contract-operator")
    return _json(200 if result.get("ok") else 409, result)


@router.post("/api/prediction/v2")
@router.post("/api/prediction/structured")
@router.post("/api/prediction/contract")
@router.post("/api/contract/predictions")
@router.post("/api/contract/prediction")
@router.post("/api/contract/register")
async def register_versioned_prediction(request: Request) -> JSONResponse:
    """新归因端：提交 ``{result: 结构化模型输出, credential: 新旧对照凭据}``。

    核验通过 -> 200 签收并回写旧列；模型身份等不相容 -> 409 可核对回执，
    同时生成挂起待补单与持久化回执。多个路径别名等价，便于不同归因端对接。
    """
    raw = await request.json()
    outcome = intake.register_envelope_dict(raw)
    return _json(outcome.status_code, outcome.body)


@router.get("/api/contract/receipts")
def list_receipts(case_ref: str | None = None, status: str | None = None) -> dict[str, Any]:
    items = intake.list_receipts(case_ref=case_ref, status=status)
    return {"total": len(items), "items": items}


@router.get("/api/contract/receipts/{receipt_id}")
def get_receipt(receipt_id: str) -> JSONResponse:
    receipt = intake.get_receipt(receipt_id)
    if receipt is None:
        return _json(404, {"ok": False, "message": f"不相容回执 {receipt_id} 不存在"})
    return _json(200, receipt)


@router.get("/api/contract/pending-materials")
@router.get("/api/contract/materials")
def pending_materials(case_ref: str | None = None) -> dict[str, Any]:
    """被拒/挂起单的待补材料清单（回退再恢复后仍可查看）。"""
    return intake.pending_materials(case_ref=case_ref)


@router.get("/api/contract/reconcile")
@router.get("/api/contract/reconciliation")
def reconcile(
    phase: str | None = None,
    contract_version: str | None = None,
    case_ref: str | None = None,
) -> dict[str, Any]:
    """新旧依赖阶段对账：各自对出已受理（签收）的原结果与原回包。"""
    return intake.reconcile(phase=phase, contract_version=contract_version, case_ref=case_ref)


@router.get("/api/contract/cases/{case_ref}/trace")
def case_trace(case_ref: str) -> dict[str, Any]:
    """同一案例跨两个来源接口的完整轨迹：案例详情、各单来源与实际状态。"""
    return intake.case_trace(case_ref)


@router.get("/api/prediction/{entry_id}/contract")
def prediction_contract_trace(entry_id: int) -> JSONResponse:
    """核查一笔预测登记的契约版本、原始请求与原回包（含签收台账/回执）。"""
    trace = intake.entry_contract_trace(entry_id)
    if trace is None:
        return _json(404, {"ok": False, "message": f"预测结果 {entry_id} 不存在或已归档"})
    return _json(200, trace)


async def _safe_json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}
