"""Append-only event ledger on SQLite (WAL mode, synchronous=FULL).

This is the single source of truth the whole system agrees on. Every other
module (runtime, checker, explorer, report) only ever *reads* this schema —
freeze it before writing anything else.

Durability discipline
----------------------
`Ledger.append()` returns only after SQLite has fsynced the write (WAL +
synchronous=FULL). The runtime MUST append an INTENT event and let this call
return *before* invoking any external tool. That ordering is what lets
recovery enumerate every step that might have executed after a crash — it
is an assumption the correctness proof in FINDINGS.md depends on, not a
nicety.

Event kinds (the vocabulary shared by runtime.py, faults/, checker/):

    DECISION    - an LLM decision was made and persisted (prompt_hash,
                  raw_response, parsed_action). Written before the INTENT
                  it produces. Never overwritten on replay (I3).
    INTENT      - the runtime is about to attempt a step. Carries
                  workflow_id, step_index, tool_name, args, effect_id,
                  capability_epoch. fsynced before any external call.
    CALLED      - the external tool call was issued (may be followed by a
                  crash before ACKED is ever written -- that gap is the
                  interesting case).
    ACKED       - the tool call returned. data includes the tool's reported
                  outcome ("ok" | "error" | "unknown") and any reconciliation
                  evidence it can offer (e.g. a queryable receipt).
    CLASSIFIED  - on recovery, the runtime classified an in-flight step as
                  SAFE_RETRY | RECONCILABLE | UNDECIDABLE (I4).
    COMMITTED   - the runtime considers this step's effect durably decided
                  (exactly the tier's guarantee, never stronger).
    COMPENSATED - a compensating action was applied.
    BLOCKED     - the runtime refuses to proceed and is waiting on human /
                  external adjudication. Carries `reason` and the evidence
                  a cooperating service would need to supply.
    REVOKED     - a capability epoch bump was recorded.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            REAL NOT NULL,
    workflow_id   TEXT NOT NULL,
    step_index    INTEGER,
    kind          TEXT NOT NULL,
    data_json     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_workflow ON events(workflow_id);
CREATE INDEX IF NOT EXISTS idx_events_step ON events(workflow_id, step_index);
"""


@dataclass(frozen=True)
class Event:
    id: int
    ts: float
    workflow_id: str
    step_index: Optional[int]
    kind: str
    data: dict

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Event":
        return cls(
            id=row["id"],
            ts=row["ts"],
            workflow_id=row["workflow_id"],
            step_index=row["step_index"],
            kind=row["kind"],
            data=json.loads(row["data_json"]),
        )


class Ledger:
    """Append-only, durable event log. One SQLite file per demo run."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._conn = sqlite3.connect(self.path, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        # FULL, not NORMAL: every commit is fsynced. This is the durability
        # assumption the whole protocol leans on. Weakening this to NORMAL
        # would silently invalidate the crash-recovery proof.
        self._conn.execute("PRAGMA synchronous=FULL;")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def append(
        self,
        kind: str,
        workflow_id: str,
        data: dict[str, Any],
        step_index: Optional[int] = None,
    ) -> int:
        """Durably append one event. Blocks until fsynced. Returns event id."""
        cur = self._conn.execute(
            "INSERT INTO events (ts, workflow_id, step_index, kind, data_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (time.time(), workflow_id, step_index, kind, json.dumps(data, sort_keys=True)),
        )
        return cur.lastrowid

    def all_events(self, workflow_id: Optional[str] = None) -> list[Event]:
        if workflow_id is None:
            rows = self._conn.execute("SELECT * FROM events ORDER BY id ASC")
        else:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE workflow_id=? ORDER BY id ASC", (workflow_id,)
            )
        return [Event.from_row(r) for r in rows]

    def events_for_step(self, workflow_id: str, step_index: int) -> list[Event]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE workflow_id=? AND step_index=? ORDER BY id ASC",
            (workflow_id, step_index),
        )
        return [Event.from_row(r) for r in rows]

    def workflows(self) -> list[str]:
        rows = self._conn.execute("SELECT DISTINCT workflow_id FROM events")
        return [r["workflow_id"] for r in rows]

    def max_step_index(self, workflow_id: str) -> int:
        row = self._conn.execute(
            "SELECT MAX(step_index) AS m FROM events WHERE workflow_id=?", (workflow_id,)
        ).fetchone()
        return -1 if row["m"] is None else row["m"]


def dump_json(path: str | Path) -> list[dict]:
    """Read every event back as plain dicts (for report/ and inspector/)."""
    with Ledger(path) as ledger:
        return [
            {
                "id": e.id,
                "ts": e.ts,
                "workflow_id": e.workflow_id,
                "step_index": e.step_index,
                "kind": e.kind,
                "data": e.data,
            }
            for e in ledger.all_events()
        ]
