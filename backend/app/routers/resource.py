"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import service_for
from app.contracts import intake as contract_intake
from app.contracts.verify import _pick, _CREDENTIAL_KEYS, _RESULT_KEYS

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


def _extract_prediction_envelope(payload: EntryPayload) -> dict[str, Any] | None:
    """从通用登记报文中识别版本化预测信封。

    支持三种投递形状：
    1. 顶层 ``{result, credential}``（EntryPayload 已声明别名）；
    2. ``{values: {result, credential}}``；
    3. ``{values: {<结构化结果字段>, credential: {...}}}`` 平铺。
    识别不到时返回 None，按旧自由字典流程处理。
    """
    if payload.result is not None and payload.credential is not None:
        return {"result": payload.result, "credential": payload.credential,
                "delivery_id": payload.delivery_id}

    values = payload.values or {}
    credential = _pick(values, _CREDENTIAL_KEYS)
    result = _pick(values, _RESULT_KEYS)
    if isinstance(credential, dict):
        if isinstance(result, dict):
            return {"result": result, "credential": credential,
                    "delivery_id": payload.delivery_id or values.get("delivery_id")}
        # 平铺：values 本身就是结构化结果，credential 是其中一个键。
        flat_result = {
            key: value for key, value in values.items()
            if key not in _CREDENTIAL_KEYS and key != "credential"
        }
        return {"result": flat_result, "credential": credential,
                "delivery_id": payload.delivery_id or values.get("delivery_id")}
    return None


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload, request: Request) -> ActionResult:
    service = require_service(module)

    # 预测模块：通用入口同时承载旧自由字典与版本化契约信封，按报文形状分派。
    if module == "prediction":
        envelope = _extract_prediction_envelope(payload)
        if envelope is not None:
            outcome = contract_intake.register_envelope_dict(envelope)
            if outcome.body.get("ok"):
                return ActionResult(
                    ok=True,
                    message=outcome.body.get("message", "预测结果已登记"),
                    entry=outcome.action_entry if isinstance(outcome.action_entry, dict) else outcome.body.get("entry"),
                )
            return ActionResult(
                ok=False,
                message=outcome.body.get("message") or "新旧预测契约不相容，已挂起待补",
                entry=outcome.action_entry if isinstance(outcome.action_entry, dict) else None,
            )

        # 旧接口重投：若客户端带幂等头且报文中没有显式请求编号，用它作为幂等键。
        idem_header = request.headers.get("idempotency-key") or request.headers.get("x-request-id")
        if idem_header and not any(
            payload.values.get(key) for key in ("请求编号", "幂等键", "request_id", "idempotency_key")
        ):
            payload.values["请求编号"] = idem_header.strip()

    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    entry, message = service.run_action(entry_id, payload.action.strip())
    return ActionResult(ok=entry is not None, message=message, entry=entry)
