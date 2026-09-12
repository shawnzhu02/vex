"""Checks I1-I4 and the progress property against a finished ledger, cross-
referenced with the tool's ground-truth `side_effects` log.

This checker must be able to catch a broken runtime, not just confirm a
correct one -- see the negative controls in tests/test_negative_controls.py,
which deliberately break each invariant and assert this module notices.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..ledger import Event, Ledger
from ..tools.base import Tool

TERMINAL_KINDS = {"COMMITTED", "BLOCKED", "COMPENSATED"}


@dataclass(frozen=True)
class Violation:
    workflow_id: str
    step_index: int | None
    invariant: str  # "I1" | "I2" | "I3" | "I4" | "PROGRESS"
    message: str

    def __str__(self) -> str:
        return f"[{self.invariant}] {self.workflow_id}/step{self.step_index}: {self.message}"


def _events_by_step(events: list[Event]) -> dict[int, list[Event]]:
    out: dict[int, list[Event]] = {}
    for e in events:
        if e.step_index is not None:
            out.setdefault(e.step_index, []).append(e)
    return out


def check_workflow(
    ledger_path: str, workflow_id: str, tool: Tool, require_progress: bool = True
) -> list[Violation]:
    violations: list[Violation] = []
    with Ledger(ledger_path) as ledger:
        events = ledger.all_events(workflow_id)

    by_step = _events_by_step(events)
    revoked_events = [e for e in events if e.kind == "REVOKED"]

    for step_index, step_events in by_step.items():
        kinds = [e.kind for e in step_events]
        committed = [e for e in step_events if e.kind == "COMMITTED"]
        intent_events = [e for e in step_events if e.kind == "INTENT"]

        # --- I1: at most one COMMITTED event, and ground truth agrees ---
        if len(committed) > 1:
            violations.append(
                Violation(workflow_id, step_index, "I1", f"{len(committed)} COMMITTED events for one step")
            )
        if committed and intent_events:
            effect_id = intent_events[0].data["effect_id"]
            n = tool.committed_count(effect_id)
            if n == 0:
                violations.append(
                    Violation(
                        workflow_id, step_index, "I1",
                        f"step COMMITTED but tool ground truth shows 0 applied effects for {effect_id} (phantom commit)",
                    )
                )
            elif n > 1:
                violations.append(
                    Violation(
                        workflow_id, step_index, "I1",
                        f"step COMMITTED but tool ground truth shows {n} applied effects for {effect_id} (duplicate effect)",
                    )
                )

        # --- I2: no COMMITTED after a capability revocation invalidated its epoch ---
        if committed and intent_events:
            intent = intent_events[0]
            used_epoch = intent.data["capability_epoch"]
            commit_ts = committed[0].ts
            for rev in revoked_events:
                if rev.data.get("new_epoch", 0) > used_epoch and rev.ts < commit_ts:
                    violations.append(
                        Violation(
                            workflow_id, step_index, "I2",
                            f"COMMITTED at epoch {used_epoch} after a revocation to epoch "
                            f"{rev.data['new_epoch']} that preceded the commit decision",
                        )
                    )

        # --- I3: replay must never recompute a persisted decision (outside the deliberate demo) ---
        i3_violations = [e for e in step_events if e.kind == "I3_VIOLATION"]
        for v in i3_violations:
            violations.append(
                Violation(
                    workflow_id, step_index, "I3",
                    f"decision recomputed on replay and diverged: {v.data['first_action']} -> "
                    f"{v.data['recomputed_action']}",
                )
            )

        # --- I4: an ambiguous step (CALLED without ACKED before a terminal event) must be CLASSIFIED ---
        called_before_terminal = "CALLED" in kinds
        acked = "ACKED" in kinds
        classified = "CLASSIFIED" in kinds
        terminal_present = any(k in TERMINAL_KINDS for k in kinds)
        if called_before_terminal and not acked and terminal_present and not classified:
            violations.append(
                Violation(
                    workflow_id, step_index, "I4",
                    "step reached a terminal event after CALLED without ACKED, but was never CLASSIFIED "
                    "(ambiguity resolved without being typed)",
                )
            )

        # --- PROGRESS: every step must eventually reach a terminal event ---
        if require_progress and intent_events and not terminal_present:
            violations.append(
                Violation(workflow_id, step_index, "PROGRESS", "step has an INTENT but never reached a terminal event")
            )

    return violations


def check_all(ledger_path: str, tool: Tool, require_progress: bool = True) -> list[Violation]:
    with Ledger(ledger_path) as ledger:
        workflow_ids = ledger.workflows()
    out: list[Violation] = []
    for wf in workflow_ids:
        out.extend(check_workflow(ledger_path, wf, tool, require_progress=require_progress))
    return out
