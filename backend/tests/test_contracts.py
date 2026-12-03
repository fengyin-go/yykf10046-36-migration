#!/usr/bin/env python3
"""契约层单元测试（标准库 unittest，无需 pytest/httpx）。

运行：

    cd backend && .venv/bin/python tests/test_contracts.py

覆盖：旧字符串分数解析与逐字保留、v2 模型校验、同一预测核验的正反例、
幂等键稳定性，以及基于临时 SQLite 的签收/拒签/阶段/对账全链路。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

_TMP_DB = Path(tempfile.mkdtemp(prefix="s11-contract-test-")) / "test.sqlite3"
os.environ["WORKBENCH_DB"] = str(_TMP_DB)

from app.contracts.compat import run_compatibility_check  # noqa: E402
from app.contracts.models import (  # noqa: E402
    LegacyPredictionContract,
    StructuredPredictionResult,
    VersionedPredictionRegistration,
)
from app.contracts.verify import (  # noqa: E402
    legacy_idempotency_key,
    normalize_score,
    parse_legacy_score,
    parse_registration_envelope,
    verify_registration,
)
from app.contracts import intake  # noqa: E402
from app.store import store  # noqa: E402


def good_envelope(*, wrong_model: bool = False, link_mismatch: bool = False,
                  score_mismatch: bool = False) -> dict:
    model = (
        {"model_id": "unknown-model", "model_version": "9.9.9-x"}
        if wrong_model else {"model_id": "attribution-text-cls", "model_version": "2.4.1"}
    )
    pred = "PRED-UT-1"
    cred_pred = "PRED-UT-2" if link_mismatch else pred
    result_score = 0.5 if score_mismatch else 0.87
    return {
        "result": {
            "contract": "prediction.contract/v2",
            "prediction_id": pred,
            "case_ref": "CASE-UT-1",
            "category": "账单逾期咨询",
            "score": result_score,
            "score_scale": "ratio",
            "model": model,
            "source": "unit-b",
            "request_id": "REQ-UT-1",
        },
        "credential": {
            "credential_id": "CRED-UT-1",
            "prediction_id": cred_pred,
            "case_ref": "CASE-UT-1",
            "legacy": {"case_ref": "CASE-UT-1", "category": "账单逾期咨询", "score_raw": "0.87"},
            "structured": {
                "prediction_id": cred_pred,
                "case_ref": "CASE-UT-1",
                "category": "账单逾期咨询",
                "score": 0.87,
                "score_scale": "ratio",
                "model_id": "attribution-text-cls",
                "model_version": "2.4.1",
            },
        },
    }


class ScoreParsingTests(unittest.TestCase):
    def test_string_scores_normalized(self):
        self.assertEqual(parse_legacy_score("0.87"), (0.87, "ratio"))
        self.assertEqual(parse_legacy_score("87%"), (0.87, "percent"))
        self.assertEqual(parse_legacy_score("87"), (0.87, "percent"))
        self.assertEqual(parse_legacy_score("1"), (1.0, "ratio"))
        self.assertAlmostEqual(normalize_score(87, "percent"), 0.87)
        self.assertAlmostEqual(normalize_score(0.9, "ratio"), 0.9)

    def test_unparseable_raises(self):
        from app.contracts.verify import ScoreParseError
        with self.assertRaises(ScoreParseError):
            parse_legacy_score("高置信")

    def test_legacy_contract_keeps_string(self):
        model = LegacyPredictionContract.model_validate(
            {"案例编号": "C1", "预测类别": "X", "置信度": "0.87"}
        )
        dumped = model.model_dump()
        self.assertIsInstance(dumped["score_raw"], str)
        self.assertEqual(dumped["score_raw"], "0.87")


class VerificationTests(unittest.TestCase):
    def test_consistent_envelope_accepted(self):
        reg = parse_registration_envelope(good_envelope())
        outcome = verify_registration(reg)
        self.assertTrue(outcome.accept, [r.code for r in outcome.reasons])
        self.assertEqual(outcome.materials, [])

    def test_wrong_model_rejected_with_codes(self):
        reg = parse_registration_envelope(good_envelope(wrong_model=True))
        outcome = verify_registration(reg)
        codes = {r.code for r in outcome.reasons}
        self.assertFalse(outcome.accept)
        self.assertIn("MODEL_NOT_REGISTERED", codes)
        self.assertIn("MODEL_IDENTITY_MISMATCH", codes)
        self.assertTrue(any(m.code == "MODEL_IDENTITY_PROOF" for m in outcome.materials))

    def test_prediction_link_mismatch_rejected(self):
        reg = parse_registration_envelope(good_envelope(link_mismatch=True))
        outcome = verify_registration(reg)
        self.assertFalse(outcome.accept)
        self.assertIn("PREDICTION_IDENTITY_LINK", {r.code for r in outcome.reasons})

    def test_score_mismatch_rejected(self):
        reg = parse_registration_envelope(good_envelope(score_mismatch=True))
        outcome = verify_registration(reg)
        self.assertFalse(outcome.accept)
        self.assertIn("SCORE_MISMATCH", {r.code for r in outcome.reasons})

    def test_flat_and_alias_envelope(self):
        flat = {**good_envelope()["result"], "credential": good_envelope()["credential"]}
        reg = parse_registration_envelope(flat)
        self.assertEqual(reg.result.prediction_id, "PRED-UT-1")
        self.assertEqual(reg.credential.credential_id, "CRED-UT-1")


class IdempotencyKeyTests(unittest.TestCase):
    def test_legacy_key_stable_and_source_sensitive(self):
        values = {"案例编号": "C", "预测类别": "X", "置信度": "0.9", "来源": "A"}
        self.assertEqual(legacy_idempotency_key(values), legacy_idempotency_key({**values}))
        other_source = {**values, "来源": "B"}
        self.assertNotEqual(legacy_idempotency_key(values), legacy_idempotency_key(other_source))
        explicit = {**values, "请求编号": "REQ-X"}
        self.assertEqual(legacy_idempotency_key(explicit), "v1:req:REQ-X")


class CompatReportTests(unittest.TestCase):
    def test_compat_report_green(self):
        report = run_compatibility_check()
        self.assertTrue(report["ok"], [c for c in report["checks"] if not c["ok"]])
        self.assertEqual(report["pydantic_version"], "2.14.3")


class IntakeLedgerTests(unittest.TestCase):
    def test_legacy_register_idempotent_and_traceable(self):
        values = {"案例编号": "CASE-UT-DB", "预测类别": "账单咨询", "置信度": "0.72",
                  "来源": "unit-a", "请求编号": "UT-OLD-1"}
        first = intake.register_legacy(values)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.kind, "accepted")
        old_id = first.action_entry["id"]
        second = intake.register_legacy(dict(values))
        self.assertEqual(second.kind, "replayed")
        self.assertEqual(second.action_entry["id"], old_id)
        self.assertTrue(second.action_entry.get("idempotent_replay"))
        trace = intake.entry_contract_trace(old_id)
        self.assertEqual(trace["contract_version"], "prediction.contract/v1")
        self.assertEqual(trace["signoff"]["raw_request"]["values"]["置信度"], "0.72")
        self.assertEqual(trace["signoff"]["original_response"]["entry"]["id"], old_id)

    def test_v2_accept_reject_phase_reconcile(self):
        ok = intake.register_envelope_dict(good_envelope())
        self.assertEqual(ok.status_code, 200, ok.body)
        self.assertEqual(ok.kind, "accepted")
        new_id = ok.action_entry["id"]
        self.assertEqual(ok.action_entry["置信度"], "0.87")  # 凭据字符串回写旧列

        bad_env = good_envelope(wrong_model=True)
        # 错误身份的拒单必须使用独立投递/预测标识，避免命中好单的幂等键。
        bad_env["result"]["request_id"] = "REQ-UT-BAD"
        bad_env["result"]["prediction_id"] = "PRED-UT-BAD"
        bad_env["credential"]["credential_id"] = "CRED-UT-BAD"
        bad_env["credential"]["prediction_id"] = "PRED-UT-BAD"
        bad_env["credential"]["structured"]["prediction_id"] = "PRED-UT-BAD"
        bad = intake.register_envelope_dict(bad_env)
        self.assertEqual(bad.status_code, 409)
        self.assertEqual(bad.kind, "rejected")
        receipt_id = bad.body["receipt_id"]
        self.assertTrue(receipt_id.startswith("RCP-"))
        self.assertEqual(intake.get_receipt(receipt_id)["receipt_id"], receipt_id)
        suspended_id = bad.body["entry_id"]
        row = store.find("prediction", suspended_id)
        self.assertEqual(row["status"], "挂起待补")
        self.assertTrue(row["待补材料"])

        # 重投被拒单 -> 同一回执
        bad_again = intake.register_envelope_dict(dict(bad_env))
        self.assertEqual(bad_again.kind, "replayed")
        self.assertEqual(bad_again.body["receipt_id"], receipt_id)

        # 阶段回退/恢复
        rb = intake.rollback_to_legacy("单元测试回退")
        self.assertTrue(rb["ok"] and rb["phase"] == "legacy")
        recon = intake.reconcile(case_ref="CASE-UT-1")
        versions = {g["contract_version"]: g["count"] for g in recon["groups"]}
        self.assertEqual(versions.get("prediction.contract/v2"), 1)
        trace = intake.entry_contract_trace(new_id)
        self.assertEqual(trace["signoff"]["phase_at_acceptance"], "versioned")
        rs = intake.restore_versioned("单元测试恢复")
        self.assertTrue(rs["ok"] and rs["phase"] == "versioned")

        pending = intake.pending_materials(case_ref="CASE-UT-1")
        self.assertGreaterEqual(pending["total"], 1)
        ct = intake.case_trace("CASE-UT-1")
        self.assertEqual(len(ct["predictions"]), 2)  # 1 采纳 + 1 挂起
        self.assertTrue(any(p["status"] == "挂起待补" for p in ct["predictions"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
