from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import CandidateRecord, DataRFCRecord, EvaluationRecord, PromotionBundle


class StateStore:
    """SQLite-backed ledger for candidates, evaluations, RFCs, and journal events."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS candidates (
                    candidate_id TEXT PRIMARY KEY,
                    baseline_id TEXT NOT NULL,
                    manifest_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    patch_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS evaluations (
                    evaluation_id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    baseline_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    artifact_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    notes TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS data_rfcs (
                    rfc_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    hypothesis TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    path TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS promotions (
                    candidate_id TEXT PRIMARY KEY,
                    baseline_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    gate_report_json TEXT NOT NULL,
                    bundle_path TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS journal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )

    def append_journal(self, event_type: str, payload: dict[str, Any], created_at: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO journal(created_at, event_type, payload_json) VALUES (?, ?, ?)",
                (created_at, event_type, json.dumps(payload, sort_keys=True)),
            )

    def save_candidate(self, record: CandidateRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO candidates
                (candidate_id, baseline_id, manifest_path, created_at, status, patch_json, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.candidate_id,
                    record.baseline_id,
                    record.manifest_path,
                    record.created_at,
                    record.status,
                    json.dumps(record.patch, sort_keys=True),
                    json.dumps(record.metadata, sort_keys=True),
                ),
            )
        self.append_journal("candidate.created", record.to_dict(), record.created_at)

    def get_candidate(self, candidate_id: str) -> CandidateRecord:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM candidates WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown candidate '{candidate_id}'")
        return CandidateRecord(
            candidate_id=row["candidate_id"],
            baseline_id=row["baseline_id"],
            manifest_path=row["manifest_path"],
            created_at=row["created_at"],
            status=row["status"],
            patch=json.loads(row["patch_json"]),
            metadata=json.loads(row["metadata_json"]),
        )

    def list_candidates(self, baseline_id: str | None = None) -> list[CandidateRecord]:
        query = "SELECT * FROM candidates"
        params: list[Any] = []
        if baseline_id is not None:
            query += " WHERE baseline_id = ?"
            params.append(baseline_id)
        query += " ORDER BY created_at"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            CandidateRecord(
                candidate_id=row["candidate_id"],
                baseline_id=row["baseline_id"],
                manifest_path=row["manifest_path"],
                created_at=row["created_at"],
                status=row["status"],
                patch=json.loads(row["patch_json"]),
                metadata=json.loads(row["metadata_json"]),
            )
            for row in rows
        ]

    def save_evaluation(self, record: EvaluationRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO evaluations
                (evaluation_id, candidate_id, baseline_id, kind, metrics_json, artifact_path, created_at, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.evaluation_id,
                    record.candidate_id,
                    record.baseline_id,
                    record.kind,
                    json.dumps(record.metrics, sort_keys=True),
                    record.artifact_path,
                    record.created_at,
                    record.notes,
                ),
            )
        self.append_journal("evaluation.recorded", record.to_dict(), record.created_at)

    def list_evaluations(self, candidate_id: str, kind: str | None = None) -> list[EvaluationRecord]:
        query = "SELECT * FROM evaluations WHERE candidate_id = ?"
        params: list[Any] = [candidate_id]
        if kind:
            query += " AND kind = ?"
            params.append(kind)
        query += " ORDER BY created_at"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            EvaluationRecord(
                evaluation_id=row["evaluation_id"],
                candidate_id=row["candidate_id"],
                baseline_id=row["baseline_id"],
                kind=row["kind"],
                metrics=json.loads(row["metrics_json"]),
                artifact_path=row["artifact_path"],
                created_at=row["created_at"],
                notes=row["notes"],
            )
            for row in rows
        ]

    def save_data_rfc(self, record: DataRFCRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO data_rfcs
                (rfc_id, title, hypothesis, source_type, status, created_at, path)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.rfc_id,
                    record.title,
                    record.hypothesis,
                    record.source_type,
                    record.status,
                    record.created_at,
                    record.path,
                ),
            )
        self.append_journal("data_rfc.created", record.to_dict(), record.created_at)

    def save_promotion(self, record: PromotionBundle) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO promotions
                (candidate_id, baseline_id, created_at, decision, gate_report_json, bundle_path)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.candidate_id,
                    record.baseline_id,
                    record.created_at,
                    record.decision,
                    json.dumps(record.gate_report, sort_keys=True),
                    record.bundle_path,
                ),
            )
        self.append_journal("promotion.bundle_created", record.to_dict(), record.created_at)

    def count_journal_events(self, event_type: str, date_prefix: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS n
                FROM journal
                WHERE event_type = ? AND created_at LIKE ?
                """,
                (event_type, f"{date_prefix}%"),
            ).fetchone()
        return int(row["n"] if row else 0)

    def sum_journal_field(self, event_type: str, date_prefix: str, field: str) -> float:
        total = 0.0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json
                FROM journal
                WHERE event_type = ? AND created_at LIKE ?
                """,
                (event_type, f"{date_prefix}%"),
            ).fetchall()
        for row in rows:
            payload = json.loads(row["payload_json"])
            total += float(payload.get(field, 0.0))
        return total

    def list_journal_events(self, event_type: str | None = None, date_prefix: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        query = "SELECT created_at, event_type, payload_json FROM journal"
        clauses: list[str] = []
        params: list[Any] = []
        if event_type is not None:
            clauses.append("event_type = ?")
            params.append(event_type)
        if date_prefix is not None:
            clauses.append("created_at LIKE ?")
            params.append(f"{date_prefix}%")
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            {
                "created_at": row["created_at"],
                "event_type": row["event_type"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]
