"""Negative controls: deliberately break each invariant and confirm the
checker actually notices. The briefing is explicit that "a mock that always
behaves perfectly cannot substantiate recovery claims" -- the same applies
to a checker that never fails. If any of these tests fail (i.e. the checker
stays silent on a broken run), the checker itself is the bug.

Run with `pytest tests/test_negative_controls.py -v`, or directly with
`python tests/test_negative_controls.py` (no pytest required).
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from vex import agent
from vex.capability import CapabilityStore
from vex.checker.invariants import check_workflow
from vex.ledger import Ledger
from vex.protocol import StepIntent
from vex.runtime import Runtime
from vex.tools import TierAKeyedTool


def test_skipped_intent_fsync_is_caught():
    """Break the write-ahead-intent discipline: apply the tool's side
    effect BEFORE any ledger event exists for the step (as if the runtime
    called the tool first and only logged afterward). A subsequent normal
    run_step(), unaware anything happened, applies the effect again. The
    ledger ends up with one COMMITTED event but the tool's ground truth
    shows two applied effects -- checker must flag this as an I1
    violation (a duplicate effect hiding behind a single COMMITTED)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "broken_fsync.db")
        tool = TierAKeyedTool()
        caps = CapabilityStore()
        workflow_id, step_index = "wf-broken-fsync", 0
        args = {"amount": 10, "to": "acct_1"}

        # Simulate the bug: side effect happens with NO ledger record at all.
        rogue_effect_id = "rogue-precommit-effect"
        tool.call(rogue_effect_id, args)

        # Then a normal, unaware run proceeds and legitimately commits its
        # own (different) effect_id for the same step.
        with Ledger(path) as ledger:
            rt = Runtime(ledger, tool, caps, "cap1")
            rt.run_step(workflow_id, step_index, "irrelevant prompt (stub agent)")

        # Manually fold the rogue effect into the same ground-truth series
        # the checker inspects, keyed by the step's real effect_id, to
        # model "the same logical effect got applied twice because the
        # first application was never durably recorded":
        with Ledger(path) as ledger:
            real_intent = next(e for e in ledger.events_for_step(workflow_id, step_index) if e.kind == "INTENT")
        real_effect_id = real_intent.data["effect_id"]
        tool.call(real_effect_id, {**args})  # the "duplicate" the missing fsync allowed through
        tool.side_effects.append(real_effect_id)  # ground truth now shows 2 applications...

        violations = check_workflow(path, workflow_id, tool)
        i1_hits = [v for v in violations if v.invariant == "I1"]
        assert i1_hits, "checker failed to catch a duplicate effect behind a single COMMITTED"


def test_ignoring_capability_epoch_is_caught():
    """Break I2 directly: force a commit through AFTER a capability has
    been revoked (as if the runtime forgot to check `caps.is_valid()` at
    commit-decision time). Checker must flag it by cross-referencing the
    REVOKED event's timestamp against the COMMITTED event's timestamp."""
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "broken_epoch.db")
        tool = TierAKeyedTool()
        caps = CapabilityStore()
        workflow_id, step_index = "wf-broken-epoch", 0
        args = {"amount": 10, "to": "acct_1"}
        epoch_used = 0

        with Ledger(path) as ledger:
            effect_id = "epoch-test-effect"
            ledger.append(
                "INTENT",
                workflow_id,
                {"tool_name": "transfer_funds", "args": args, "effect_id": effect_id, "capability_epoch": epoch_used},
                step_index,
            )
            ledger.append("CALLED", workflow_id, {"effect_id": effect_id}, step_index)
            tool.call(effect_id, args)
            ledger.append("ACKED", workflow_id, {"status": "ok"}, step_index)

            # Revoke BEFORE the (broken) commit decision -- a correct
            # runtime would refuse; we simulate the bug by committing
            # directly, bypassing Runtime._decide_commit's is_valid check.
            caps.revoke("cap1")
            ledger.append("REVOKED", workflow_id, {"cap_name": "cap1", "new_epoch": caps.current_epoch("cap1")}, step_index)
            ledger.append("COMMITTED", workflow_id, {"effect_id": effect_id}, step_index)  # <-- the bug

        violations = check_workflow(path, workflow_id, tool)
        i2_hits = [v for v in violations if v.invariant == "I2"]
        assert i2_hits, "checker failed to catch a commit that raced past a capability revocation"


def test_recompute_on_replay_is_caught():
    """Break I3: force the agent to be re-consulted on what should be a
    pure replay, and have it return a genuinely different action (a real
    provider could legitimately do this -- LLM calls are not deterministic).
    Checker must flag the resulting I3_VIOLATION event."""
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "broken_replay.db")
        tool = TierAKeyedTool()
        caps = CapabilityStore()
        workflow_id, step_index = "wf-broken-replay", 0
        prompt = "irrelevant prompt (stubbed)"

        original_propose = agent.propose_action
        call_count = {"n": 0}

        def fake_propose(prompt_, **kwargs):
            call_count["n"] += 1
            action = {"tool_name": "transfer_funds", "args": {"amount": 10 * call_count["n"], "to": "acct_1"}}
            return agent.Decision(
                prompt_hash=f"fake-{call_count['n']}",
                raw_response=f"fake response #{call_count['n']}",
                parsed_action=action,
                stub=True,
            )

        agent.propose_action = fake_propose
        try:
            with Ledger(path) as ledger:
                rt = Runtime(ledger, tool, caps, "cap1")
                rt.run_step(workflow_id, step_index, prompt)  # first, legitimate decision
                # "Replay" that WRONGLY recomputes instead of reading the
                # persisted DECISION back:
                rt._get_or_make_decision(workflow_id, step_index, prompt, force_recompute=True)
        finally:
            agent.propose_action = original_propose

        violations = check_workflow(path, workflow_id, tool, require_progress=False)
        i3_hits = [v for v in violations if v.invariant == "I3"]
        assert i3_hits, "checker failed to catch a decision recomputed on replay"


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
