#!/usr/bin/env python3
"""S11 端到端验收脚本：按任务书最后一段的操作顺序演练契约迁移全流程。

演练内容（每一步都有断言并写入报告）：

1. 用原接口 ``POST /api/prediction`` 发一笔字符串分数，再用原详情
   ``GET /api/prediction/{id}`` 核对旧值完整（``置信度`` 仍是字符串 "0.87"）。
2. 切换/恢复过程中重复投递同一笔旧单（幂等，不产生第二条）；同时从新版接口
   交来带新旧对照凭据的结构化候选回包；案例轨迹里每个来源的单各自保留来源与
   实际状态。
3. 从新版接口发结构化结果但模型身份错误 -> 得到持久化、可按 receipt_id 核对的
   不相容回执，被拒单进入“挂起待补”。
4. 回退契约阶段再恢复：被拒单的待补材料可查；旧字符串（v1）与新结构化（v2）
   两类已签收原结果都能通过对账/契约轨迹对出版本与原回包；直接查 SQLite
   台账确认原数据库中的签收仍在。

默认自己拉起一个 uvicorn（端口 8123，使用 backend/runtime/workbench.sqlite3）；
也可以对已在运行的服务执行：

    .venv/bin/python scripts/verify_scenario.py --base-url http://127.0.0.1:8000

仅使用 Python 标准库。退出码 0 表示全部核对通过。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPORT_PATH = BACKEND_DIR / "runtime" / "verify_scenario_report.json"

CONTRACT_V1 = "prediction.contract/v1"
CONTRACT_V2 = "prediction.contract/v2"
CATEGORY = "账单逾期归属咨询"
OLD_SCORE = "0.87"
MODEL_ID = "attribution-text-cls"
MODEL_VER = "2.4.1"
SOURCE_A = "source-a-legacy-attribution"
SOURCE_B = "source-b-structured-model"


class CheckBook:
    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.failures: list[str] = []

    def check(self, step: str, name: str, ok: bool, detail: str = "") -> bool:
        record = {"step": step, "name": name, "ok": bool(ok), "detail": detail}
        self.steps.append(record)
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {step} :: {name}" + (f" — {detail}" if detail and not ok else ""))
        if not ok:
            self.failures.append(f"{step} :: {name} — {detail}")
        return bool(ok)

    def section(self, title: str) -> None:
        print("\n" + "=" * 78)
        print(title)
        print("=" * 78)


class Client:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def call(self, method: str, path: str, body=None, query: dict | None = None):
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                parsed = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                parsed = {"raw": raw}
            return exc.code, parsed


def start_server(port: int, db_path: Path):
    (BACKEND_DIR / "runtime").mkdir(parents=True, exist_ok=True)
    log_path = BACKEND_DIR / "runtime" / "verify-server.log"
    log = log_path.open("wb")
    env = os.environ.copy()
    env["WORKBENCH_DB"] = str(db_path)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    client = Client(f"http://127.0.0.1:{port}")
    deadline = time.time() + 45
    last_error = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            log.close()
            raise RuntimeError(f"uvicorn 提前退出，见 {log_path}")
        try:
            status, body = client.call("GET", "/api/health")
            if status == 200 and body.get("ok"):
                return proc, client, log, log_path
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
        time.sleep(0.5)
    proc.terminate()
    raise TimeoutError(f"服务 45s 内未就绪：{last_error}；日志 {log_path}")


def legacy_old_body(ts: int, case_ref: str) -> dict:
    return {
        "values": {
            "案例编号": case_ref,
            "预测类别": CATEGORY,
            "置信度": OLD_SCORE,  # 旧格式：字符串分数
            "模型版本": "legacy-string-scorer/1.0.0",
            "登记编号": f"PRED-OLD-{ts}",
            "负责人": "旧归因端值班员",
            "附注": "S11 验收：旧接口字符串分数",
            "来源": SOURCE_A,
            "请求编号": f"OLD-REQ-{ts}",
        }
    }


def v2_envelope(ts: int, case_ref: str, *, wrong_model: bool = False, variant: str = "ok") -> dict:
    pred_id = f"PRED-V2-{ts}" if variant == "ok" else f"PRED-BAD-{variant}-{ts}"
    cred_id = f"CRED-V2-{ts}" if variant == "ok" else f"CRED-BAD-{variant}-{ts}"
    if wrong_model:
        model = {"model_id": "unknown-attribution-model", "model_version": "0.0.0-wrong",
                 "model_name": "来路不明模型"}
        cred_model = {"model_id": MODEL_ID, "model_version": MODEL_VER}  # 凭据仍是真实身份 -> 身份不一致
    else:
        model = {"model_id": MODEL_ID, "model_version": MODEL_VER,
                 "model_name": "本地文本分类模型", "run_id": f"run-{ts}"}
        cred_model = {"model_id": MODEL_ID, "model_version": MODEL_VER}
    result = {
        "contract": CONTRACT_V2,
        "prediction_id": pred_id,
        "case_ref": case_ref,
        "category": CATEGORY,
        "score": 0.87,
        "score_scale": "ratio",
        "model": model,
        "source": SOURCE_B,
        "request_id": f"NEW-REQ-{variant}-{ts}",
        "produced_at": "2026-12-03T09:00:00+08:00",
        "reasoning": "账单逾期关键词与历史工单匹配，置信度 0.87",
    }
    credential = {
        "credential_id": cred_id,
        "prediction_id": pred_id,
        "case_ref": case_ref,
        "legacy": {
            "case_ref": case_ref,
            "category": CATEGORY,
            "score_raw": OLD_SCORE,
            "model_version": "legacy-string-scorer/1.0.0",
            "source": SOURCE_A,
        },
        "structured": {
            "prediction_id": pred_id,
            "case_ref": case_ref,
            "category": CATEGORY,
            "score": 0.87,
            "score_scale": "ratio",
            **cred_model,
        },
        "mapping_version": "prediction-field-mapping/1.0",
        "issuer": "contract-migration-gateway",
        "claimed_verdict": "compatible",
    }
    return {"result": result, "credential": credential}


def run(base_url: str, db_path: Path | None, spawned: bool) -> tuple[bool, dict]:
    book = CheckBook()
    client = Client(base_url)
    ts = int(time.time())
    case_ref = f"CASE-S11-{ts}"
    report: dict = {"case_ref": case_ref, "base_url": base_url, "ts": ts, "steps": book.steps}

    # 0. 健康检查与契约信息 ---------------------------------------------------
    book.section("步骤 0：服务健康与契约清单")
    status, health = client.call("GET", "/api/health")
    book.check("0-health", "健康检查返回 ok 且声明双契约",
               status == 200 and health.get("ok") is True and CONTRACT_V2 in health.get("contracts", []),
               json.dumps(health, ensure_ascii=False)[:200])
    status, info = client.call("GET", "/api/contract/info")
    book.check("0-info", "契约信息列出 v1/v2、阶段与模型目录",
               status == 200 and info.get("current_contract") == CONTRACT_V2
               and len(info.get("catalog_models", [])) >= 3 and bool(info.get("endpoints", {}).get("versioned_register")))

    # 1. 先在案例登记模块用原接口建案例（同一案例的归集根） --------------------
    book.section("步骤 1：原接口登记案例并按原详情核对")
    case_body = {"values": {
        "案例描述": f"S11 契约迁移演练案例 {ts}",
        "收集渠道": SOURCE_A,
        "收件日期": "2026-12-03",
        "紧急程度": "高",
        "登记编号": case_ref,
        "负责人": "演练员",
        "附注": "同一案例接收两个来源的预测",
    }}
    status, created = client.call("POST", "/api/case", case_body)
    case_id = (created.get("entry") or {}).get("id")
    book.check("1-case-create", "POST /api/case 成功登记",
               status == 200 and created.get("ok") is True and isinstance(case_id, int),
               json.dumps(created, ensure_ascii=False)[:300])
    status, case_detail = client.call("GET", f"/api/case/{case_id}")
    book.check("1-case-detail", "原案例详情可读取且登记编号完整",
               status == 200 and case_detail.get("登记编号") == case_ref
               and case_detail.get("案例描述", "").startswith("S11 契约迁移演练案例"),
               json.dumps(case_detail, ensure_ascii=False)[:300])

    # 2. 原接口发字符串分数 + 原详情核对旧值 ---------------------------------
    book.section("步骤 2：原接口发送旧字符串分数，原详情核对旧值完整")
    old_body = legacy_old_body(ts, case_ref)
    status, old_created = client.call("POST", "/api/prediction", old_body)
    old_entry = old_created.get("entry") or {}
    old_id = old_entry.get("id")
    book.check("2-old-post", "POST /api/prediction（{values} 自由字典）受理旧单",
               status == 200 and old_created.get("ok") is True and isinstance(old_id, int),
               json.dumps(old_created, ensure_ascii=False)[:300])
    book.check("2-old-score-type", "响应中置信度仍是字符串 '0.87'",
               old_entry.get("置信度") == OLD_SCORE and isinstance(old_entry.get("置信度"), str),
               repr(old_entry.get("置信度")))
    status, old_detail = client.call("GET", f"/api/prediction/{old_id}")
    book.check("2-old-detail", "原详情查询旧值完整（案例/类别/字符串分数/模型版本/来源）",
               status == 200 and old_detail.get("置信度") == OLD_SCORE
               and old_detail.get("预测类别") == CATEGORY
               and old_detail.get("案例编号") == case_ref
               and old_detail.get("模型版本") == "legacy-string-scorer/1.0.0"
               and old_detail.get("来源") == SOURCE_A
               and old_detail.get("contract_version") == CONTRACT_V1,
               json.dumps(old_detail, ensure_ascii=False)[:400])
    status, old_trace = client.call("GET", f"/api/prediction/{old_id}/contract")
    book.check("2-old-trace", "旧单契约轨迹含 v1 版本、原始请求与原回包",
               status == 200 and old_trace.get("contract_version") == CONTRACT_V1
               and (old_trace.get("signoff") or {}).get("raw_request", {}).get("values", {}).get("置信度") == OLD_SCORE
               and (old_trace.get("signoff") or {}).get("original_response", {}).get("entry", {}).get("id") == old_id,
               json.dumps(old_trace, ensure_ascii=False)[:400])

    # 3. 切换前兼容闸门 + 切换 ------------------------------------------------
    book.section("步骤 3：版本兼容校验纳入流程并执行切换")
    status, compat = client.call("GET", "/api/contract/compatibility")
    book.check("3-compat", "构建同款兼容校验 8 项全过",
               status == 200 and compat.get("ok") is True and compat.get("passed") == compat.get("check_count"),
               json.dumps([c for c in compat.get("checks", []) if not c["ok"]], ensure_ascii=False))
    status, switch = client.call("POST", "/api/contract/switch",
                                {"reason": f"S11 演练切换 {ts}", "actor": "verify-script"})
    book.check("3-switch", "切换到 versioned 阶段成功（闸门通过才切）",
               status == 200 and switch.get("ok") is True and switch.get("phase") == "versioned",
               json.dumps(switch, ensure_ascii=False)[:300])
    status, phase = client.call("GET", "/api/contract/phase")
    book.check("3-phase", "阶段状态持久化为 versioned 且有流转历史",
               phase.get("phase") == "versioned" and len(phase.get("history", [])) >= 1)

    # 4. 切换/恢复中重复投递旧单（同一报文重投） ------------------------------
    book.section("步骤 4：重复投递旧单 —— 幂等返回同一签收，不产生第二条")
    status, old_redeliver = client.call("POST", "/api/prediction", old_body)
    redelivered_entry = old_redeliver.get("entry") or {}
    book.check("4-old-redelivery", "旧单重投返回 ok 且仍是原 id",
               status == 200 and old_redeliver.get("ok") is True
               and redelivered_entry.get("id") == old_id,
               json.dumps(old_redeliver, ensure_ascii=False)[:300])
    book.check("4-old-replay-flag", "重投响应带 idempotent_replay 标记",
               redelivered_entry.get("idempotent_replay") is True)
    status, old_detail2 = client.call("GET", f"/api/prediction/{old_id}")
    book.check("4-old-detail-unchanged", "重投后原详情旧值依旧完整",
               old_detail2.get("置信度") == OLD_SCORE and old_detail2.get("预测类别") == CATEGORY)
    status, listed = client.call("GET", "/api/prediction", query={"案例编号": case_ref, "size": 200})
    old_rows = [r for r in listed.get("items", []) if r.get("contract_version") == CONTRACT_V1
                and r.get("idempotency_key", "").startswith("v1:")]
    book.check("4-old-single-row", "该案例的 v1 旧单只有一条登记（重投未重复落库）",
               listed.get("total", 0) >= 1 and len([r for r in listed["items"] if r.get("案例编号") == case_ref
                                                     and r.get("contract_version") == CONTRACT_V1]) == 1,
               f"total={listed.get('total')}")

    # 5. 新版候选回包（迟到的新回包，来源 B，带对照凭据） ----------------------
    book.section("步骤 5：新版结构化结果 + 新旧对照凭据，同一案例第二来源")
    good_env = v2_envelope(ts, case_ref)
    status, v2_created = client.call("POST", "/api/prediction/v2", good_env)
    v2_entry = v2_created.get("entry") or {}
    new_id = v2_entry.get("id")
    book.check("5-v2-accept", "正确模型身份的新版登记被采纳签收（200）",
               status == 200 and v2_created.get("ok") is True and isinstance(new_id, int)
               and (v2_created.get("verification") or {}).get("consistent") is True,
               json.dumps(v2_created, ensure_ascii=False)[:500])
    book.check("5-v2-mapped-legacy-fields", "采纳后旧列回写：置信度沿用凭据字符串 '0.87'，类别/案例一致",
               v2_entry.get("置信度") == OLD_SCORE and v2_entry.get("预测类别") == CATEGORY
               and v2_entry.get("案例编号") == case_ref
               and v2_entry.get("contract_version") == CONTRACT_V2
               and v2_entry.get("model_id") == MODEL_ID and v2_entry.get("model_version") == MODEL_VER,
               json.dumps(v2_entry, ensure_ascii=False)[:400])
    book.check("5-v2-source", "新单保留来源 B 接口标识",
               v2_entry.get("来源") == SOURCE_B and v2_entry.get("credential_id") == good_env["credential"]["credential_id"])
    status, new_detail = client.call("GET", f"/api/prediction/{new_id}")
    book.check("5-v2-detail", "新版记录原详情可读且含核验结论",
               status == 200 and new_detail.get("contract_version") == CONTRACT_V2
               and new_detail.get("verification", {}).get("consistent") is True)
    status, new_trace = client.call("GET", f"/api/prediction/{new_id}/contract")
    book.check("5-v2-trace", "新单契约轨迹保存原始结构化回包与对照凭据",
               status == 200 and new_trace.get("contract_version") == CONTRACT_V2
               and (new_trace.get("signoff") or {}).get("raw_request", {}).get("result", {}).get("model", {}).get("model_id") == MODEL_ID
               and new_trace.get("signoff", {}).get("credential_id") == good_env["credential"]["credential_id"])

    # 6. 新版候选也重复投递（跨端点 + 同端点），均幂等对出原单 ----------------
    book.section("步骤 6：新版候选回包重复投递 —— 跨通用入口与 v2 入口均幂等")
    status, generic_replay = client.call("POST", "/api/prediction",
                                         {"result": good_env["result"], "credential": good_env["credential"]})
    gr_entry = generic_replay.get("entry") or {}
    book.check("6-generic-dispatch-replay", "通用 /api/prediction 识别信封并重放原新单",
               status == 200 and generic_replay.get("ok") is True and gr_entry.get("id") == new_id
               and gr_entry.get("idempotent_replay") is True,
               json.dumps(generic_replay, ensure_ascii=False)[:300])
    status, v2_replay = client.call("POST", "/api/prediction/v2", good_env)
    book.check("6-v2-redelivery", "v2 端点重复投递返回同一签收",
               status == 200 and v2_replay.get("ok") is True and (v2_replay.get("entry") or {}).get("id") == new_id
               and v2_replay.get("idempotent_replay") is True)

    # 7. 两笔已签收单按原动作推进状态，实际状态各自保留 ------------------------
    book.section("步骤 7：两来源单据执行原状态动作，详情保留各自实际状态")
    for eid, label in ((old_id, "v1 旧单"), (new_id, "v2 新单")):
        status, action = client.call("POST", f"/api/prediction/{eid}/actions", {"action": "提交确认"})
        book.check(f"7-action-{eid}", f"{label} 执行“提交确认”成功",
                   status == 200 and action.get("ok") is True, json.dumps(action, ensure_ascii=False)[:200])
    status, old_after = client.call("GET", f"/api/prediction/{old_id}")
    status, new_after = client.call("GET", f"/api/prediction/{new_id}")
    book.check("7-statuses", "两单状态均为“待确认”且来源不串",
               old_after.get("status") == "待确认" and old_after.get("来源") == SOURCE_A
               and new_after.get("status") == "待确认" and new_after.get("来源") == SOURCE_B)

    # 8. 错误模型身份 -> 可核对的不相容回执 -----------------------------------
    book.section("步骤 8：新版结构化结果携带错误模型身份 -> 不相容回执 + 挂起待补")
    bad_env = v2_envelope(ts, case_ref, wrong_model=True, variant="bad1")
    status, bad_receipt = client.call("POST", "/api/prediction/v2", bad_env)
    rcp1 = bad_receipt.get("receipt_id")
    codes1 = {r.get("code") for r in bad_receipt.get("reasons", [])}
    book.check("8-bad-http", "错误模型身份返回 409 与结构化回执",
               status == 409 and bad_receipt.get("kind") == "contract_incompatible"
               and bad_receipt.get("ok") is False and isinstance(rcp1, str) and rcp1.startswith("RCP-"),
               f"status={status} body={json.dumps(bad_receipt, ensure_ascii=False)[:400]}")
    book.check("8-bad-codes", "回执原因含模型身份不匹配/未登记",
               {"MODEL_IDENTITY_MISMATCH", "MODEL_NOT_REGISTERED"} & codes1 == {"MODEL_NOT_REGISTERED", "MODEL_IDENTITY_MISMATCH"}
               or "MODEL_NOT_REGISTERED" in codes1, f"codes={sorted(codes1)}")
    book.check("8-bad-materials", "回执给出待补材料清单",
               len(bad_receipt.get("pending_materials", [])) >= 1
               and all(m.get("code") and m.get("label") for m in bad_receipt["pending_materials"]),
               json.dumps(bad_receipt.get("pending_materials"), ensure_ascii=False)[:300])
    suspended1 = bad_receipt.get("entry_id")
    status, rcp_fetch = client.call("GET", f"/api/contract/receipts/{rcp1}")
    book.check("8-receipt-query", "回执可按 receipt_id 独立核对（持久化）",
               status == 200 and rcp_fetch.get("receipt_id") == rcp1 and rcp_fetch.get("case_ref") == case_ref)
    status, pending = client.call("GET", "/api/contract/pending-materials", query={"case_ref": case_ref})
    pending_ids = {i.get("receipt_id") for i in pending.get("items", [])}
    book.check("8-pending-list", "待补材料列表包含被拒单回执",
               pending.get("total", 0) >= 1 and rcp1 in pending_ids,
               f"receipts={pending_ids}")
    status, susp_detail = client.call("GET", f"/api/prediction/{suspended1}")
    book.check("8-suspended-detail", "被拒单详情为“挂起待补”且带材料与回执号",
               status == 200 and susp_detail.get("status") == "挂起待补"
               and susp_detail.get("receipt_id") == rcp1
               and len(susp_detail.get("待补材料", [])) >= 1,
               json.dumps(susp_detail, ensure_ascii=False)[:400])

    # 9. 通用入口的 values 平铺形状同样拒签并回 ActionResult 风格 -------------
    book.section("步骤 9：通用 /api/prediction 平铺新版报文 + 错误身份同样出回执")
    bad_env2 = v2_envelope(ts, case_ref, wrong_model=True, variant="bad2")
    flat_values = {**bad_env2["result"], "credential": bad_env2["credential"]}
    status, generic_bad = client.call("POST", "/api/prediction", {"values": flat_values})
    gb_entry = generic_bad.get("entry") or {}
    gb_receipt = gb_entry.get("receipt") or {}
    rcp2 = gb_receipt.get("receipt_id")
    book.check("9-generic-bad", "通用入口识别平铺契约并返回 ok=false 与内嵌回执",
               status == 200 and generic_bad.get("ok") is False and isinstance(rcp2, str) and rcp2.startswith("RCP-")
               and gb_entry.get("status") == "挂起待补",
               json.dumps(generic_bad, ensure_ascii=False)[:500])
    status, _ = client.call("GET", f"/api/contract/receipts/{rcp2}")
    book.check("9-generic-receipt-persisted", "通用入口产生的回执同样可查", status == 200)

    # 10. 回退契约阶段 -------------------------------------------------------
    book.section("步骤 10：出错后回退契约阶段 —— 已签收请求仍可核查版本与原回包")
    status, rollback = client.call("POST", "/api/contract/rollback",
                                  {"reason": f"S11 验收回退 {ts}", "actor": "verify-script"})
    book.check("10-rollback", "回退成功且阶段为 legacy",
               status == 200 and rollback.get("ok") is True and rollback.get("phase") == "legacy",
               json.dumps(rollback, ensure_ascii=False)[:200])
    status, phase_rb = client.call("GET", "/api/contract/phase")
    book.check("10-phase-legacy", "阶段查询确认 legacy 且历史含回退事件",
               phase_rb.get("phase") == "legacy"
               and any(h.get("to") == "legacy" for h in phase_rb.get("history", [])))

    status, reconcile = client.call("GET", "/api/contract/reconcile", query={"case_ref": case_ref})
    groups = {g["contract_version"]: g for g in reconcile.get("groups", [])}
    book.check("10-reconcile-groups", "对账按 v1/v2 两个契约版本分组对出已受理原结果",
               reconcile.get("total_accepted") == 2 and CONTRACT_V1 in groups and CONTRACT_V2 in groups
               and groups[CONTRACT_V1]["count"] == 1 and groups[CONTRACT_V2]["count"] == 1,
               json.dumps({"total": reconcile.get("total_accepted"),
                           "groups": {k: v["count"] for k, v in groups.items()}}, ensure_ascii=False))
    v1_orig = next((a for a in groups.get(CONTRACT_V1, {}).get("accepted", []) if a["entry_id"] == old_id), None)
    v2_orig = next((a for a in groups.get(CONTRACT_V2, {}).get("accepted", []) if a["entry_id"] == new_id), None)
    book.check("10-v1-original", "v1 已签收原结果可对出：原回包字符串分数完整",
               v1_orig is not None
               and v1_orig["original_response"]["entry"]["置信度"] == OLD_SCORE
               and v1_orig["original_request"]["values"]["请求编号"] == f"OLD-REQ-{ts}"
               and v1_orig["phase"] == "versioned")
    book.check("10-v2-original", "v2 已签收原结果可对出：原回包与模型身份完整",
               v2_orig is not None
               and v2_orig["original_response"]["entry"]["contract_version"] == CONTRACT_V2
               and v2_orig["original_request"]["result"]["model"]["model_id"] == MODEL_ID
               and v2_orig["credential_id"] == good_env["credential"]["credential_id"])
    for eid, label in ((old_id, "v1"), (new_id, "v2")):
        status, trace = client.call("GET", f"/api/prediction/{eid}/contract")
        book.check(f"10-trace-{label}", f"回退后 {label} 单据契约轨迹仍可核查版本和原回包",
                   status == 200 and trace.get("signoff") is not None
                   and trace["signoff"].get("original_response") is not None)
    status, legacy_list = client.call("GET", "/api/prediction", query={"案例编号": case_ref})
    book.check("10-old-interface-readable", "回退后原查询接口仍能读到旧登记字段",
               any(r.get("id") == old_id and r.get("置信度") == OLD_SCORE for r in legacy_list.get("items", [])))

    # 11. 恢复版本化阶段 ------------------------------------------------------
    book.section("步骤 11：回退后恢复版本化契约")
    status, restore = client.call("POST", "/api/contract/restore",
                                  {"reason": f"S11 验收恢复 {ts}", "actor": "verify-script"})
    book.check("11-restore", "恢复成功（兼容闸门通过）且阶段回到 versioned",
               status == 200 and restore.get("ok") is True and restore.get("phase") == "versioned",
               json.dumps(restore, ensure_ascii=False)[:300])
    status, phase_rs = client.call("GET", "/api/contract/phase")
    book.check("11-phase-restored", "阶段查询确认 versioned", phase_rs.get("phase") == "versioned")

    # 12. 最终核查：被拒单材料 + 两类签收 + 案例轨迹 + 数据库台账 --------------
    book.section("步骤 12：最终核查 —— 被拒单待补材料与两类可核对原结果")
    status, final_pending = client.call("GET", "/api/contract/pending-materials", query={"case_ref": case_ref})
    final_items = final_pending.get("items", [])
    book.check("12-pending-two", "两笔被拒单的待补材料均在清单中且材料非空",
               final_pending.get("total", 0) >= 2
               and all(len(i.get("pending_materials", [])) >= 1 for i in final_items),
               f"total={final_pending.get('total')}")
    status, trace_case = client.call("GET", f"/api/contract/cases/{case_ref}/trace")
    preds = trace_case.get("predictions", [])
    by_id = {p.get("id"): p for p in preds}
    book.check("12-case-trace", "案例轨迹保留案例本体与全部 4 张单据（2 签收 + 2 挂起）",
               status == 200 and (trace_case.get("case") or {}).get("登记编号") == case_ref
               and len(preds) == 4,
               f"predictions={[(p.get('id'), p.get('status'), p.get('来源')) for p in preds]}")
    book.check("12-sources-status", "各单保留原来源与实际状态：A 旧单待确认 / B 新单待确认 / 两拒单挂起待补",
               by_id.get(old_id, {}).get("来源") == SOURCE_A and by_id.get(old_id, {}).get("status") == "待确认"
               and by_id.get(new_id, {}).get("来源") == SOURCE_B and by_id.get(new_id, {}).get("status") == "待确认"
               and by_id.get(suspended1, {}).get("status") == "挂起待补"
               and any(p.get("status") == "挂起待补" for p in preds))
    status, final_recon = client.call("GET", "/api/contract/reconcile", query={"case_ref": case_ref})
    book.check("12-reconcile-final", "最终对账：该案例恰好两类各一笔已签收原结果",
               final_recon.get("total_accepted") == 2
               and {g["contract_version"]: g["count"] for g in final_recon["groups"]} == {CONTRACT_V1: 1, CONTRACT_V2: 1})
    status, receipts_list = client.call("GET", "/api/contract/receipts", query={"case_ref": case_ref})
    book.check("12-receipts", "不相容回执共 2 份且都可列表核对", receipts_list.get("total") == 2)

    if spawned and db_path is not None and db_path.exists():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            signoff_count = conn.execute(
                "SELECT COUNT(*) c FROM contract_signoffs WHERE case_ref=?", (case_ref,)).fetchone()["c"]
            accepted_count = conn.execute(
                "SELECT COUNT(*) c FROM contract_signoffs WHERE case_ref=? AND outcome='accepted'",
                (case_ref,)).fetchone()["c"]
            receipt_count = conn.execute(
                "SELECT COUNT(*) c FROM contract_receipts WHERE case_ref=?", (case_ref,)).fetchone()["c"]
            modules_ok = conn.execute(
                "SELECT COUNT(*) c FROM modules WHERE name='prediction'").fetchone()["c"]
            conn.close()
            book.check("12-sqlite-ledger", "原 SQLite 数据库内签收台账/回执/模块表持久可查",
                       modules_ok == 1 and signoff_count == 2 and accepted_count == 2 and receipt_count == 2,
                       f"signoffs={signoff_count} accepted={accepted_count} receipts={receipt_count} modules={modules_ok}")
        except Exception as exc:  # noqa: BLE001
            book.check("12-sqlite-ledger", "直接读取 SQLite 台账", False, repr(exc))
    else:
        book.check("12-sqlite-ledger", "外部 base-url 模式跳过本地 SQLite 直查", True, "未指定本地库")

    report["passed"] = len(book.steps) - len(book.failures)
    report["total_checks"] = len(book.steps)
    report["failures"] = book.failures
    report["ok"] = not book.failures
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report["ok"], report


def main() -> int:
    parser = argparse.ArgumentParser(description="S11 预测契约迁移端到端验收")
    parser.add_argument("--base-url", default=None, help="对已运行的服务执行（不自行拉起）")
    parser.add_argument("--port", type=int, default=8123, help="自行拉起服务时的端口")
    parser.add_argument("--db", default=str(BACKEND_DIR / "runtime" / "workbench.sqlite3"),
                        help="自行拉起服务时使用的 SQLite 路径")
    args = parser.parse_args()

    proc = None
    log = None
    if args.base_url:
        base_url = args.base_url
        db_path = None
        spawned = False
        print(f"对已运行服务执行验收：{base_url}")
    else:
        db_path = Path(args.db)
        print(f"自行拉起 uvicorn：127.0.0.1:{args.port}，数据库 {db_path}")
        proc, client, log, log_path = start_server(args.port, db_path)
        base_url = client.base_url
        spawned = True
        print(f"服务已就绪，日志：{log_path}")

    try:
        ok, report = run(base_url, db_path, spawned)
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            if log is not None:
                log.close()

    print("\n" + "#" * 78)
    print(f"验收核对：{report['passed']}/{report['total_checks']} 项通过")
    if report["failures"]:
        print("失败项：")
        for item in report["failures"]:
            print(f"  - {item}")
        print(f"详细报告：{REPORT_PATH}")
        return 1
    print("全部通过：旧字符串分数旧值完整；旧单重投幂等；新结构化结果+对照凭据采纳；")
    print("错误模型身份出可核对不相容回执并挂起待补；回滚/恢复后两类签收原结果均可核查。")
    print(f"详细报告：{REPORT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
