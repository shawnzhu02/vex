"""Deterministic fault injection primitives.

`crash_and_recover` is the core primitive: run a step in "process 1" until
it raises SimulatedCrash at the requested fault point, then throw that
process away and construct a genuinely fresh Runtime + Ledger connection
("process 2") to recover -- this is a real simulated restart, not a mocked
one; the SQLite connection is actually closed and reopened.

Everything here is seeded/deterministic: no `random` module is used at this
layer (that lives in faults/scenarios.py's sweep mode). A given sequence of
calls with the same inputs always produces the same ledger.
"""
from __future__ import annotations

from typing import Callable, Optional

from ..capability import CapabilityStore
from ..ledger import Ledger
from ..protocol import FaultPoint, Outcome, SimulatedCrash
from ..runtime import Runtime
from ..tools.base import Tool


def crash_and_recover(
    ledger_path: str,
    tool: Tool,
    caps: CapabilityStore,
    cap_name: str,
    workflow_id: str,
    step_index: int,
    prompt: str,
    crash_after: FaultPoint,
    between_crash_and_recovery: Optional[Callable[[], None]] = None,
) -> tuple[Optional[Outcome], bool]:
    """Run step, crash at `crash_after`, optionally do something to the
    external world (`between_crash_and_recovery` -- e.g. revoke a
    capability, heal a partition) while the "process" is down, then recover
    with a brand new Runtime instance. Returns (outcome, did_crash)."""
    crashed = False
    with Ledger(ledger_path) as ledger1:
        rt1 = Runtime(ledger1, tool, caps, cap_name)
        try:
            outcome = rt1.run_step(workflow_id, step_index, prompt, crash_after=crash_after)
            return outcome, False
        except SimulatedCrash:
            crashed = True

    if between_crash_and_recovery is not None:
        between_crash_and_recovery()

    with Ledger(ledger_path) as ledger2:
        rt2 = Runtime(ledger2, tool, caps, cap_name)
        outcome = rt2.recover_step(workflow_id, step_index)
    return outcome, crashed


def retry_recovery(
    ledger_path: str,
    tool: Tool,
    caps: CapabilityStore,
    cap_name: str,
    workflow_id: str,
    step_index: int,
) -> Optional[Outcome]:
    """Simulate a later recovery attempt (e.g. after a partition heals)
    without a fresh crash -- just a fresh process reading the same ledger."""
    with Ledger(ledger_path) as ledger:
        rt = Runtime(ledger, tool, caps, cap_name)
        return rt.recover_step(workflow_id, step_index)
