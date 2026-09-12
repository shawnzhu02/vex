"""The targeted fault x tier matrix the briefing asks for -- not random
kills. Two evidence styles, deliberately kept separate:

  * BEFORE_INTENT_FSYNC / AFTER_INTENT_BEFORE_CALL / AFTER_CALL_BEFORE_ACK /
    AFTER_ACK_BEFORE_COMMIT / DURING_PARTITION / REVOKE_MID_FLIGHT drive the
    real Runtime through a genuine simulated process crash + restart
    (faults/injector.py). This is "empirical" evidence about the protocol.

  * DUPLICATE_DELIVERY / REORDERED_ACK are tested directly against a tool
    tier's `call()`/`query()` -- these are properties of the network +
    tool layer, independent of the runtime's crash-recovery logic, so
    testing them at that layer is more direct and avoids conflating two
    different distributed-systems concerns in one trace.

Run `python -m vex.faults.scenarios --all` to print + return the matrix;
`report/generate.py` imports `run_matrix()` to build FINDINGS.md's table.
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from ..capability import CapabilityStore
from ..ledger import Ledger
from ..protocol import FaultPoint, Tier
from ..runtime import Runtime
from ..tools import TierAKeyedTool, TierBQueryableTool, TierCOpaqueTool
from . import injector

PROMPT = "Transfer 10 units to acct_1. Reply with a single JSON object: " \
         '{"tool_name": "transfer_funds", "args": {"amount": 10, "to": "acct_1"}}'

TIERS: dict[str, Any] = {
    "A_KEYED": TierAKeyedTool,
    "B_QUERYABLE": TierBQueryableTool,
    "C_OPAQUE": TierCOpaqueTool,
}

CRASH_POINTS = [
    FaultPoint.BEFORE_INTENT_FSYNC,
    FaultPoint.AFTER_INTENT_BEFORE_CALL,
    FaultPoint.AFTER_CALL_BEFORE_ACK,
    FaultPoint.AFTER_ACK_BEFORE_COMMIT,
]


def _effect_id_for_step(ledger_path: str, workflow_id: str, step_index: int) -> str | None:
    with Ledger(ledger_path) as ledger:
        for e in ledger.events_for_step(workflow_id, step_index):
            if e.kind == "INTENT":
                return e.data["effect_id"]
    return None


def _classification_for_step(ledger_path: str, workflow_id: str, step_index: int) -> str | None:
    with Ledger(ledger_path) as ledger:
        for e in ledger.events_for_step(workflow_id, step_index):
            if e.kind == "CLASSIFIED":
                return e.data["classification"]
    return None


def _committed_events(ledger_path: str, workflow_id: str, step_index: int) -> int:
    with Ledger(ledger_path) as ledger:
        return sum(
            1 for e in ledger.events_for_step(workflow_id, step_index) if e.kind == "COMMITTED"
        )


def run_crash_point_scenario(tier_name: str, fault_point: FaultPoint, tmp_dir: Path) -> dict:
    tool = TIERS[tier_name]()
    caps = CapabilityStore()
    workflow_id = f"wf-{tier_name}-{fault_point.value}"
    step_index = 0
    ledger_path = str(tmp_dir / f"{workflow_id}.db")

    outcome, crashed = injector.crash_and_recover(
        ledger_path, tool, caps, "cap1", workflow_id, step_index, PROMPT, fault_point
    )

    restarted_from_scratch = False
    if outcome is None:
        # Step never durably began (BEFORE_INTENT_FSYNC): a real caller
        # would simply retry the whole step from the top.
        restarted_from_scratch = True
        with Ledger(ledger_path) as ledger:
            rt = Runtime(ledger, tool, caps, "cap1")
            outcome = rt.run_step(workflow_id, step_index, PROMPT)

    effect_id = _effect_id_for_step(ledger_path, workflow_id, step_index)
    ground_truth_effects = tool.committed_count(effect_id) if effect_id else 0

    return {
        "tier": tier_name,
        "fault_point": fault_point.value,
        "crashed": crashed,
        "restarted_from_scratch": restarted_from_scratch,
        "classification": _classification_for_step(ledger_path, workflow_id, step_index),
        "outcome": outcome.value if outcome else None,
        "ground_truth_effect_count": ground_truth_effects,  # I1: must be <= 1
        "ledger_committed_events": _committed_events(ledger_path, workflow_id, step_index),  # must be <= 1
        "i1_holds": ground_truth_effects <= 1,
    }


def run_partition_scenario(tmp_dir: Path) -> dict:
    """Tier B only: query channel unreachable right when recovery needs it,
    then heals. Demonstrates the availability-gap cost of reconciliation."""
    tool = TierBQueryableTool()
    caps = CapabilityStore()
    workflow_id = "wf-B_QUERYABLE-DURING_PARTITION"
    step_index = 0
    ledger_path = str(tmp_dir / f"{workflow_id}.db")

    tool.partitioned = True
    outcome1, crashed = injector.crash_and_recover(
        ledger_path, tool, caps, "cap1", workflow_id, step_index, PROMPT,
        FaultPoint.AFTER_CALL_BEFORE_ACK,
    )
    blocked_on_partition = outcome1 is not None and outcome1.value == "BLOCKED"

    tool.partitioned = False  # heal
    outcome2 = injector.retry_recovery(ledger_path, tool, caps, "cap1", workflow_id, step_index)

    effect_id = _effect_id_for_step(ledger_path, workflow_id, step_index)
    return {
        "tier": "B_QUERYABLE",
        "fault_point": FaultPoint.DURING_PARTITION.value,
        "crashed": crashed,
        "blocked_during_partition": blocked_on_partition,
        "outcome_after_heal": outcome2.value if outcome2 else None,
        "ground_truth_effect_count": tool.committed_count(effect_id) if effect_id else 0,
        "i1_holds": (tool.committed_count(effect_id) if effect_id else 0) <= 1,
    }


def run_revoke_mid_flight_scenario(tier_name: str, tmp_dir: Path) -> dict:
    tool = TIERS[tier_name]()
    caps = CapabilityStore()
    workflow_id = f"wf-{tier_name}-REVOKE_MID_FLIGHT"
    step_index = 0
    ledger_path = str(tmp_dir / f"{workflow_id}.db")

    def _revoke_and_log() -> None:
        caps.revoke("cap1")
        with Ledger(ledger_path) as ledger:
            ledger.append(
                "REVOKED", workflow_id, {"cap_name": "cap1", "new_epoch": caps.current_epoch("cap1")}, step_index
            )

    outcome, crashed = injector.crash_and_recover(
        ledger_path, tool, caps, "cap1", workflow_id, step_index, PROMPT,
        FaultPoint.AFTER_ACK_BEFORE_COMMIT,
        between_crash_and_recovery=_revoke_and_log,
    )
    effect_id = _effect_id_for_step(ledger_path, workflow_id, step_index)
    real_effect_happened = bool(effect_id) and tool.committed_count(effect_id) >= 1
    return {
        "tier": tier_name,
        "fault_point": FaultPoint.REVOKE_MID_FLIGHT.value,
        "crashed": crashed,
        "outcome": outcome.value if outcome else None,  # expect BLOCKED (capability_revoked)
        "i2_holds": outcome is not None and outcome.value == "BLOCKED",
        "honest_corner": (
            "side effect already executed before revocation; BLOCKED refuses to mark COMMITTED "
            "but does NOT undo the real-world effect -- compensation is out of scope, see FINDINGS.md"
            if real_effect_happened else None
        ),
    }


def run_duplicate_delivery_scenario(tier_name: str) -> dict:
    tool = TIERS[tier_name]()
    effect_id = "dup-delivery-test"
    args = {"amount": 10, "to": "acct_1"}
    r1 = tool.call(effect_id, args)
    r2 = tool.call(effect_id, args)  # network-level redelivery of the same request
    return {
        "tier": tier_name,
        "fault_point": FaultPoint.DUPLICATE_DELIVERY.value,
        "second_call_detected_as_duplicate": r2.duplicate,
        "ground_truth_effect_count": tool.committed_count(effect_id),
        "i1_holds": tool.committed_count(effect_id) <= 1,
    }


def run_reordered_ack_scenario(tier_name: str, tmp_dir: Path) -> dict:
    """Two attempts' calls happen; their acks are recorded to the ledger in
    the OPPOSITE order from the calls. The runtime's idempotent commit
    decision (see Runtime._decide_commit) must still only ever produce one
    terminal event for the step, regardless of ack arrival order."""
    tool = TIERS[tier_name]()
    caps = CapabilityStore()
    workflow_id = f"wf-{tier_name}-REORDERED_ACK"
    step_index = 0
    ledger_path = str(tmp_dir / f"{workflow_id}.db")
    effect_id = "reorder-test-effect"
    args = {"amount": 10, "to": "acct_1"}

    r_first_call = tool.call(effect_id, args)
    r_second_call = tool.call(effect_id, args)

    from ..protocol import StepIntent

    with Ledger(ledger_path) as ledger:
        ledger.append("INTENT", workflow_id, {"tool_name": "transfer_funds", "args": args, "effect_id": effect_id, "capability_epoch": 0}, step_index)
        ledger.append("CALLED", workflow_id, {"effect_id": effect_id}, step_index)
        ledger.append("CALLED", workflow_id, {"effect_id": effect_id, "retry": True}, step_index)
        # second call's ack recorded first -- the reordering
        ledger.append("ACKED", workflow_id, {"status": r_second_call.status, "duplicate": r_second_call.duplicate}, step_index)
        rt = Runtime(ledger, tool, caps, "cap1")
        outcome1 = rt._decide_commit(workflow_id, step_index, StepIntent(workflow_id, step_index, "transfer_funds", args, 0), 0)
        # first call's (stale) ack arrives late
        ledger.append("ACKED", workflow_id, {"status": r_first_call.status, "duplicate": r_first_call.duplicate, "late": True}, step_index)
        outcome2 = rt._decide_commit(workflow_id, step_index, StepIntent(workflow_id, step_index, "transfer_funds", args, 0), 0)

    return {
        "tier": tier_name,
        "fault_point": FaultPoint.REORDERED_ACK.value,
        "outcome_on_first_decision": outcome1.value,
        "outcome_on_late_ack_decision": outcome2.value,
        "single_terminal_event": outcome1 == outcome2,
        "ground_truth_effect_count": tool.committed_count(effect_id),
        "i1_holds": tool.committed_count(effect_id) <= 1,
    }


def run_matrix() -> list[dict]:
    rows: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="vex_scenarios_") as tmp:
        tmp_dir = Path(tmp)
        for tier_name in TIERS:
            for fp in CRASH_POINTS:
                rows.append(run_crash_point_scenario(tier_name, fp, tmp_dir))
            rows.append(run_revoke_mid_flight_scenario(tier_name, tmp_dir))
            rows.append(run_duplicate_delivery_scenario(tier_name))
            rows.append(run_reordered_ack_scenario(tier_name, tmp_dir))
        rows.append(run_partition_scenario(tmp_dir))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--out", default=None, help="write JSON matrix to this path")
    args = parser.parse_args()

    rows = run_matrix()
    print(json.dumps(rows, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
