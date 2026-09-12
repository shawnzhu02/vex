"""The INTENT -> CALLED -> ACKED -> COMMITTED state machine, and the
effect_id derivation that makes I1 (no duplicate committed effect) and
I2 (authorization freshness) compose instead of conflict.

effect_id design
-----------------
    effect_id = SHA256(workflow_id || step_index || canonical_json(args) || capability_epoch)

Deterministic across replay -> the same *authorized* retry always produces
the same effect_id, so a Tier-A/B tool can dedup on it (I1). Capability-epoch
-sensitive -> once a capability is revoked and its epoch bumped, a retry of
the same step computes a *different* effect_id and is therefore refused
rather than silently honored as if it were the original authorized action
(I2). One derivation, two invariants — call this out in FINDINGS.md.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def derive_effect_id(
    workflow_id: str, step_index: int, args: dict, capability_epoch: int
) -> str:
    payload = "|".join(
        [workflow_id, str(step_index), canonical_json(args), str(capability_epoch)]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class Tier(str, Enum):
    """The guarantee a tool declares. The runtime never promises more than
    the declared tier allows — see checker/invariants.py which verifies the
    tool actually behaves as declared, rather than trusting the label."""

    A_KEYED = "A_KEYED"          # honors an idempotency key -> exactly-once
    B_QUERYABLE = "B_QUERYABLE"  # no key, but can be asked "did X happen?"
    C_OPAQUE = "C_OPAQUE"        # no key, no query, non-idempotent effect


class Classification(str, Enum):
    """I4: on recovery, an in-flight step must be classified, never guessed."""

    SAFE_RETRY = "SAFE_RETRY"        # provably not yet executed -> retry
    RECONCILABLE = "RECONCILABLE"    # ambiguous, but tool can be queried
    UNDECIDABLE = "UNDECIDABLE"      # ambiguous and unresolvable -> BLOCK


class Outcome(str, Enum):
    COMMITTED = "COMMITTED"
    COMPENSATED = "COMPENSATED"
    BLOCKED = "BLOCKED"


class FaultPoint(str, Enum):
    """The targeted fault points the briefing asks for -- not random kills.
    The first four are literal crash-and-exit points inside run_step();
    the last four are injected by faults/scenarios.py composing runtime
    primitives (revoke, duplicate call, reordered ack, partition) rather
    than by crashing the process. See faults/injector.py and scenarios.py."""

    BEFORE_INTENT_FSYNC = "BEFORE_INTENT_FSYNC"
    AFTER_INTENT_BEFORE_CALL = "AFTER_INTENT_BEFORE_CALL"
    AFTER_CALL_BEFORE_ACK = "AFTER_CALL_BEFORE_ACK"   # the hard case
    AFTER_ACK_BEFORE_COMMIT = "AFTER_ACK_BEFORE_COMMIT"
    DURING_PARTITION = "DURING_PARTITION"
    REVOKE_MID_FLIGHT = "REVOKE_MID_FLIGHT"
    DUPLICATE_DELIVERY = "DUPLICATE_DELIVERY"
    REORDERED_ACK = "REORDERED_ACK"


class SimulatedCrash(Exception):
    """Raised by runtime.py when a crash_after= fault point is hit. Callers
    (faults/injector.py) catch this, then simulate a fresh process by
    constructing a new Runtime over the same ledger and calling
    recover_step()."""

    def __init__(self, point: FaultPoint):
        super().__init__(f"simulated crash at {point.value}")
        self.point = point


@dataclass(frozen=True)
class StepIntent:
    workflow_id: str
    step_index: int
    tool_name: str
    args: dict
    capability_epoch: int

    @property
    def effect_id(self) -> str:
        return derive_effect_id(
            self.workflow_id, self.step_index, self.args, self.capability_epoch
        )
