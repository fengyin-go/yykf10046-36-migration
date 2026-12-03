"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
            # 契约迁移持久化：阶段开关、签收台账、不相容回执。
            # 与 modules 同库，回滚代码/契约阶段后这些签收仍可直接核查。
            db.execute(
                "CREATE TABLE IF NOT EXISTS contract_state ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS contract_signoffs ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "signoff_id TEXT NOT NULL UNIQUE,"
                "created_at TEXT NOT NULL,"
                "contract_version TEXT NOT NULL,"
                "phase TEXT NOT NULL,"
                "module TEXT NOT NULL DEFAULT 'prediction',"
                "entry_id INTEGER,"
                "case_ref TEXT,"
                "source TEXT,"
                "request_id TEXT,"
                "idempotency_key TEXT,"
                "credential_id TEXT,"
                "outcome TEXT NOT NULL,"
                "raw_request TEXT NOT NULL,"
                "original_response TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_signoffs_case ON contract_signoffs(case_ref)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_signoffs_key ON contract_signoffs(idempotency_key)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS contract_receipts ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "receipt_id TEXT NOT NULL UNIQUE,"
                "created_at TEXT NOT NULL,"
                "kind TEXT NOT NULL,"
                "status TEXT NOT NULL,"
                "case_ref TEXT,"
                "prediction_id TEXT,"
                "idempotency_key TEXT,"
                "payload TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_receipts_case ON contract_receipts(case_ref)"
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    # ----- 契约迁移：阶段状态 / 签收台账 / 不相容回执 -----

    def kv_get(self, key: str, default=None):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT value FROM contract_state WHERE key=?", (key,)
            ).fetchone()
        return json.loads(row[0]) if row else default

    def kv_set(self, key: str, value) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO contract_state(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False), now_iso()),
            )

    def insert_signoff(self, record: dict) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO contract_signoffs (signoff_id, created_at, contract_version, phase, "
                "module, entry_id, case_ref, source, request_id, idempotency_key, credential_id, "
                "outcome, raw_request, original_response) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record["signoff_id"], record["created_at"], record["contract_version"],
                    record["phase"], record.get("module", "prediction"), record.get("entry_id"),
                    record.get("case_ref"), record.get("source"), record.get("request_id"),
                    record.get("idempotency_key"), record.get("credential_id"), record["outcome"],
                    json.dumps(record.get("raw_request", {}), ensure_ascii=False),
                    json.dumps(record.get("original_response", {}), ensure_ascii=False),
                ),
            )

    def find_signoff_by_key(self, idempotency_key: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM contract_signoffs WHERE idempotency_key=? ORDER BY id LIMIT 1",
                (idempotency_key,),
            ).fetchone()
        return self._signoff_row(row) if row else None

    def find_signoff_by_entry(self, entry_id: int) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM contract_signoffs WHERE entry_id=? ORDER BY id DESC LIMIT 1",
                (entry_id,),
            ).fetchone()
        return self._signoff_row(row) if row else None

    def list_signoffs(
        self,
        *,
        contract_version: str | None = None,
        phase: str | None = None,
        case_ref: str | None = None,
    ) -> list[dict]:
        sql = "SELECT * FROM contract_signoffs WHERE 1=1"
        params: list = []
        if contract_version:
            sql += " AND contract_version=?"
            params.append(contract_version)
        if phase:
            sql += " AND phase=?"
            params.append(phase)
        if case_ref:
            sql += " AND case_ref=?"
            params.append(case_ref)
        sql += " ORDER BY id"
        with closing(self.connect()) as db:
            rows = db.execute(sql, params).fetchall()
        return [self._signoff_row(row) for row in rows]

    @staticmethod
    def _signoff_row(row: sqlite3.Row | tuple) -> dict:
        columns = [
            "id", "signoff_id", "created_at", "contract_version", "phase", "module",
            "entry_id", "case_ref", "source", "request_id", "idempotency_key",
            "credential_id", "outcome", "raw_request", "original_response",
        ]
        data = dict(zip(columns, row))
        data["raw_request"] = json.loads(data.get("raw_request") or "{}")
        data["original_response"] = json.loads(data.get("original_response") or "{}")
        return data

    def insert_receipt(self, receipt: dict) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO contract_receipts (receipt_id, created_at, kind, status, case_ref, "
                "prediction_id, idempotency_key, payload) VALUES (?,?,?,?,?,?,?,?)",
                (
                    receipt["receipt_id"], receipt["received_at"], receipt.get("kind", "contract_incompatible"),
                    receipt.get("status", "suspended_pending_materials"), receipt.get("case_ref"),
                    receipt.get("prediction_id"), receipt.get("idempotency_key"),
                    json.dumps(receipt, ensure_ascii=False),
                ),
            )

    def get_receipt(self, receipt_id: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT payload FROM contract_receipts WHERE receipt_id=?", (receipt_id,)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def find_receipt_by_key(self, idempotency_key: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT payload FROM contract_receipts WHERE idempotency_key=? ORDER BY id LIMIT 1",
                (idempotency_key,),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def list_receipts(self, *, case_ref: str | None = None, status: str | None = None) -> list[dict]:
        sql = "SELECT payload FROM contract_receipts WHERE 1=1"
        params: list = []
        if case_ref:
            sql += " AND case_ref=?"
            params.append(case_ref)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id"
        with closing(self.connect()) as db:
            rows = db.execute(sql, params).fetchall()
        return [json.loads(row[0]) for row in rows]

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
