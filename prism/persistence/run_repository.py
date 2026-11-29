"""SQLite store for runs, drafts, approval decisions and benchmark results."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from prism.domain import ApprovalDecision, DraftReview, ReviewRun, now_iso
from prism.persistence.redact import redact_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, repo TEXT, pr_number INTEGER, status TEXT,
    created_at TEXT, updated_at TEXT, data TEXT
);
CREATE TABLE IF NOT EXISTS drafts (
    draft_id TEXT PRIMARY KEY, run_id TEXT, status TEXT, created_at TEXT, data TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, draft_id TEXT, type TEXT, decided_at TEXT, data TEXT
);
CREATE TABLE IF NOT EXISTS benchmark_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT, bench_id TEXT, pr_number INTEGER, config TEXT,
    run_index INTEGER, excluded INTEGER, created_at TEXT, data TEXT
);
"""


class NotFound(KeyError):
    pass


class RunRepository:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _write(self, sql: str, params: tuple) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(sql, params)

    # runs --------------------------------------------------------------
    def save_run(self, run: ReviewRun) -> None:
        run.updated_at = now_iso()
        data = redact_text(run.model_dump_json())
        self._write(
            "INSERT OR REPLACE INTO runs (run_id, repo, pr_number, status, created_at, updated_at, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run.run_id, run.repo, run.pr_number, run.status.value, run.created_at, run.updated_at, data),
        )

    def get_run(self, run_id: str) -> ReviewRun:
        with self._conn() as conn:
            row = conn.execute("SELECT data FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise NotFound(run_id)
        return ReviewRun.model_validate_json(row["data"])

    def list_runs(self, limit: int = 100) -> list[ReviewRun]:
        with self._conn() as conn:
            rows = conn.execute("SELECT data FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [ReviewRun.model_validate_json(r["data"]) for r in rows]

    # drafts ------------------------------------------------------------
    def save_draft(self, draft: DraftReview) -> None:
        self._write(
            "INSERT OR REPLACE INTO drafts (draft_id, run_id, status, created_at, data) VALUES (?, ?, ?, ?, ?)",
            (draft.draft_id, draft.run_id, draft.status.value, draft.created_at, redact_text(draft.model_dump_json())),
        )

    def get_draft(self, draft_id: str) -> DraftReview:
        with self._conn() as conn:
            row = conn.execute("SELECT data FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        if row is None:
            raise NotFound(draft_id)
        return DraftReview.model_validate_json(row["data"])

    # decisions ---------------------------------------------------------
    def save_decision(self, decision: ApprovalDecision) -> None:
        self._write(
            "INSERT INTO decisions (draft_id, type, decided_at, data) VALUES (?, ?, ?, ?)",
            (decision.draft_id, decision.type.value, decision.decided_at, redact_text(decision.model_dump_json())),
        )

    def decisions_for(self, draft_id: str) -> list[ApprovalDecision]:
        with self._conn() as conn:
            rows = conn.execute("SELECT data FROM decisions WHERE draft_id = ? ORDER BY id", (draft_id,)).fetchall()
        return [ApprovalDecision.model_validate_json(r["data"]) for r in rows]

    # benchmark ---------------------------------------------------------
    def save_result(self, bench_id: str, result: dict) -> None:
        self._write(
            "INSERT INTO benchmark_results (bench_id, pr_number, config, run_index, excluded, created_at, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (bench_id, result["pr_number"], result["config"], result.get("run_index", 0),
             int(result.get("excluded", False)), now_iso(), redact_text(json.dumps(result, default=str))),
        )

    def results_for(self, bench_id: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT data FROM benchmark_results WHERE bench_id = ? ORDER BY id", (bench_id,)).fetchall()
        return [json.loads(r["data"]) for r in rows]
