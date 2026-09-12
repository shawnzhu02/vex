"""The runtime: drives one workflow step through
INTENT -> CALLED -> ACKED -> COMMITTED, and on recovery classifies any
in-flight step as SAFE_RETRY / RECONCILABLE / UNDECIDABLE (I4) rather than
guessing.

`run_step()` is the first-attempt path; `recover_step()` is what a freshly
restarted process calls for every step that didn't reach a terminal event
(COMMITTED / BLOCKED / COMPENSATED) before the crash. faults/injector.py
drives both by catching `SimulatedCrash` and constructing a *new* Runtime
over the same ledger file, mimicking a real process restart.
"""
from __future__ import annotations

from typing import Optional

from . import agent
from .capability import CapabilityStore
from .ledger import Ledger
from .protocol import (
    Classification,
    FaultPoint,
    Outcome,
    SimulatedCrash,
    StepIntent,
    Tier,
)
from .tools.base import Tool


class Runtime:
    def __init__(
        self,
        ledger: Ledger,
        tool: Tool,
        caps: CapabilityStore,
        cap_name: str = "default",
    ):
        self.ledger = ledger
        self.tool = tool
        self.caps = caps
        self.cap_name = cap_name

    # -- first attempt -----------------------------------------------------

    def run_step(
        self,
        workflow_id: str,
        step_index: int,
        prompt: str,
        crash_after: Optional[FaultPoint] = None,
        force_recompute: bool = False,
    ) -> Outcome:
        decision = self._get_or_make_decision(workflow_id, step_index, prompt, force_recompute)
        tool_name = decision["parsed_action"]["tool_name"]
        args = decision["parsed_action"]["args"]
        epoch = self.caps.current_epoch(self.cap_name)
        intent = StepIntent(workflow_id, step_index, tool_name, args, epoch)

        if crash_after == FaultPoint.BEFORE_INTENT_FSYNC:
            raise SimulatedCrash(crash_after)  # nothing durable yet -- as if the step never began

        self.ledger.append(
            "INTENT",
            workflow_id,
            {
                "tool_name": tool_name,
                "args": args,
                "effect_id": intent.effect_id,
                "capability_epoch": epoch,
            },
            step_index,
        )  # blocks until fsynced -- recovery can now always see this step began

        if crash_after == FaultPoint.AFTER_INTENT_BEFORE_CALL:
            raise SimulatedCrash(crash_after)

        self.ledger.append("CALLED", workflow_id, {"effect_id": intent.effect_id}, step_index)
        result = self.tool.call(intent.effect_id, args)

        if crash_after == FaultPoint.AFTER_CALL_BEFORE_ACK:
            raise SimulatedCrash(crash_after)  # the hard case: side effect may have happened

        self.ledger.append(
            "ACKED",
            workflow_id,
            {"status": result.status, "duplicate": result.duplicate, "receipt": result.receipt},
            step_index,
        )

        if crash_after == FaultPoint.AFTER_ACK_BEFORE_COMMIT:
            raise SimulatedCrash(crash_after)

        return self._decide_commit(workflow_id, step_index, intent, epoch)

    # -- recovery / replay ---------------------------------------------------

    def recover_step(self, workflow_id: str, step_index: int) -> Optional[Outcome]:
        """Called by a (simulated) fresh process after a crash. Reads the
        ledger, classifies the step per I4, and either safely finishes it
        or blocks pending reconciliation. Never guesses."""
        events = self.ledger.events_for_step(workflow_id, step_index)
        kinds = {e.kind for e in events}

        if "COMMITTED" in kinds:
            return Outcome.COMMITTED
        if "COMPENSATED" in kinds:
            return Outcome.COMPENSATED
        if "INTENT" not in kinds:
            return None  # step never durably began; nothing to recover

        intent_event = next(e for e in events if e.kind == "INTENT")
        effect_id = intent_event.data["effect_id"]
        args = intent_event.data["args"]
        epoch = intent_event.data["capability_epoch"]
        intent = StepIntent(workflow_id, step_index, intent_event.data["tool_name"], args, epoch)

        already_blocked_undecidable = any(
            e.kind == "BLOCKED" and e.data.get("reason") == "undecidable_tier_c" for e in events
        )
        if already_blocked_undecidable:
            return Outcome.BLOCKED  # stays blocked until a human/adjudicator resolves it

        if "CALLED" not in kinds:
            classification = Classification.SAFE_RETRY
        elif "ACKED" not in kinds:
            # THE hard case: the call may or may not have taken effect.
            if self.tool.tier == Tier.A_KEYED:
                classification = Classification.SAFE_RETRY  # tool dedups on effect_id
            elif self.tool.tier == Tier.B_QUERYABLE:
                classification = Classification.RECONCILABLE
            else:
                classification = Classification.UNDECIDABLE
        else:
            classification = Classification.SAFE_RETRY  # ack landed; just finish the commit decision

        self.ledger.append(
            "CLASSIFIED",
            workflow_id,
            {"classification": classification.value, "effect_id": effect_id},
            step_index,
        )

        if classification == Classification.SAFE_RETRY:
            if "ACKED" not in kinds:
                self.ledger.append(
                    "CALLED", workflow_id, {"effect_id": effect_id, "retry": True}, step_index
                )
                result = self.tool.call(effect_id, args)
                self.ledger.append(
                    "ACKED",
                    workflow_id,
                    {
                        "status": result.status,
                        "duplicate": result.duplicate,
                        "receipt": result.receipt,
                        "retry": True,
                    },
                    step_index,
                )
            return self._decide_commit(workflow_id, step_index, intent, epoch)

        if classification == Classification.RECONCILABLE:
            answer = self.tool.query(effect_id)
            if answer is None:
                # Availability gap -- the honest Tier-B cost. Caller should
                # retry recover_step() once the partition heals.
                self.ledger.append(
                    "BLOCKED", workflow_id, {"reason": "query_unavailable", "effect_id": effect_id}, step_index
                )
                return Outcome.BLOCKED
            if answer is False:
                self.ledger.append(
                    "CALLED", workflow_id, {"effect_id": effect_id, "retry": True}, step_index
                )
                result = self.tool.call(effect_id, args)
                self.ledger.append(
                    "ACKED",
                    workflow_id,
                    {
                        "status": result.status,
                        "duplicate": result.duplicate,
                        "receipt": result.receipt,
                        "retry": True,
                    },
                    step_index,
                )
            return self._decide_commit(workflow_id, step_index, intent, epoch)

        # UNDECIDABLE (Tier C): block, and hand back exactly the evidence
        # a cooperating service would need to supply to resolve this.
        self.ledger.append(
            "BLOCKED",
            workflow_id,
            {
                "reason": "undecidable_tier_c",
                "effect_id": effect_id,
                "needed_evidence": "a durable record keyed by effect_id, or an idempotency key on the tool",
            },
            step_index,
        )
        return Outcome.BLOCKED

    # -- shared -------------------------------------------------------------

    def _decide_commit(
        self, workflow_id: str, step_index: int, intent: StepIntent, epoch: int
    ) -> Outcome:
        # Idempotent commit decision: if this step already reached a
        # terminal event (e.g. because a duplicated/reordered ack drove two
        # calls into _decide_commit), do NOT append a second terminal
        # event -- that would itself be an I1 violation manufactured by the
        # runtime rather than the tool. Return the existing verdict.
        existing = self.ledger.events_for_step(workflow_id, step_index)
        for e in existing:
            if e.kind in ("COMMITTED", "COMPENSATED"):
                return Outcome(e.kind)
            if e.kind == "BLOCKED" and e.data.get("reason") != "query_unavailable":
                # A permanent block (capability revoked, undecidable Tier C)
                # is terminal. "query_unavailable" is NOT -- it just means
                # the last recovery attempt hit the availability gap; a
                # later attempt (after the partition heals) must be allowed
                # to re-decide, which is exactly what this call is doing.
                return Outcome.BLOCKED

        # I2: capability must still be valid at commit-decision time, not
        # merely at the time the step started.
        if not self.caps.is_valid(self.cap_name, epoch):
            self.ledger.append(
                "BLOCKED",
                workflow_id,
                {"reason": "capability_revoked", "effect_id": intent.effect_id},
                step_index,
            )
            return Outcome.BLOCKED
        self.ledger.append("COMMITTED", workflow_id, {"effect_id": intent.effect_id}, step_index)
        return Outcome.COMMITTED

    def _get_or_make_decision(
        self, workflow_id: str, step_index: int, prompt: str, force_recompute: bool
    ) -> dict:
        events = self.ledger.events_for_step(workflow_id, step_index)
        existing = next((e for e in events if e.kind == "DECISION"), None)

        if existing is not None and not force_recompute:
            # I3: replay reads the persisted decision back. It is NEVER
            # recomputed on a real replay path.
            return existing.data

        decision = agent.propose_action(prompt, force_recompute=force_recompute)
        data = {
            "prompt_hash": decision.prompt_hash,
            "raw_response": decision.raw_response,
            "parsed_action": decision.parsed_action,
            "stub": decision.stub,
            "recomputed": force_recompute and existing is not None,
        }
        self.ledger.append("DECISION", workflow_id, data, step_index)
        if data["recomputed"] and data["parsed_action"] != existing.data["parsed_action"]:
            # This is the demo: --recompute violates I3 visibly. Record it
            # loudly so report/generate.py can surface the divergence.
            self.ledger.append(
                "I3_VIOLATION",
                workflow_id,
                {
                    "first_action": existing.data["parsed_action"],
                    "recomputed_action": data["parsed_action"],
                },
                step_index,
            )
        return data
