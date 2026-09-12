"""Exhaustive bounded state-space explorer over an ABSTRACTED transition
relation -- deliberately separate from the concrete Runtime (see the
"Explorer != fault injector" note in FINDINGS.md / the plan). Two things
this buys that the concrete runtime tests can't, cheaply:

1. A genuine exhaustive search over a bounded depth (every interleaving of
   crash / duplicate-delivery / revocation is visited, not just the 8 hand-
   picked scenarios in faults/scenarios.py).
2. A crisp encoding of the impossibility argument: the crash-between-call-
   and-ack point is modeled as ONE observable phase, `AMBIGUOUS`, that
   conceals TWO distinct hidden worlds (the effect executed / the effect
   did not execute) with identical observable state. Any recovery policy is
   a function of the observable phase alone (it cannot see which world it's
   in) -- so the DFS explores both worlds under the SAME policy decision and
   reports whenever they disagree on the ground truth.

Usage:
    python -m vex.checker.explore --tier c --policy conservative --depth 10
    python -m vex.checker.explore --tier c --policy aggressive --depth 10
    python -m vex.checker.explore --all --depth 10
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from typing import Iterator

from ..protocol import Tier


@dataclass(frozen=True)
class AbstractState:
    phase: str  # NOT_STARTED, INTENT, CALLED, AMBIGUOUS, ACKED, COMMITTED, BLOCKED
    effect_count: int       # ground truth, hidden from any recovery policy
    cap_epoch_used: int     # epoch the INTENT was authorized under
    cap_current_epoch: int  # current epoch (bumped by revoke)
    revoked_once: bool      # bound revocation to at most one per trace
    trace: tuple[str, ...]


@dataclass
class ExploreResult:
    tier: str
    policy: str
    terminal_committed: int = 0
    terminal_blocked: int = 0
    i1_counterexamples: list[tuple[str, ...]] = None
    i2_counterexamples: list[tuple[str, ...]] = None

    def __post_init__(self):
        if self.i1_counterexamples is None:
            self.i1_counterexamples = []
        if self.i2_counterexamples is None:
            self.i2_counterexamples = []


def _recover_from_ambiguous(state: AbstractState, tier: Tier, policy: str) -> list[tuple[str, AbstractState]]:
    """The recovery policy sees ONLY `state.phase == AMBIGUOUS` -- it must
    NOT (and structurally cannot, in this function) branch on
    state.effect_count. That is the whole point: the same code path below
    runs for both hidden worlds."""
    ts = state.trace
    if tier == Tier.A_KEYED:
        # SAFE_RETRY: tool dedups on effect_id, so whether or not the
        # pre-crash call executed, retrying converges to effect_count
        # either staying put (already applied) or becoming 1 (wasn't).
        # Model the dedup explicitly: retrying moves effect_count to
        # exactly 1 regardless of its current value (0 or 1).
        return [("recover:A:retry-dedup", replace(state, phase="ACKED", effect_count=1, trace=ts + ("RECOVER:A",)))]
    if tier == Tier.B_QUERYABLE:
        # RECONCILABLE: the tool's own durable log answers correctly in
        # both worlds (no partition modeled here -- that's covered
        # empirically in faults/scenarios.py's DURING_PARTITION case).
        # If effect_count==1 (executed), query says yes -> no retry.
        # If effect_count==0 (not executed), query says no -> retry once.
        if state.effect_count == 1:
            return [("recover:B:query-yes", replace(state, phase="ACKED", trace=ts + ("RECOVER:B:yes",)))]
        return [("recover:B:query-no-retry", replace(state, phase="ACKED", effect_count=1, trace=ts + ("RECOVER:B:no-retry",)))]
    # Tier C: no key, no query -- the policy CANNOT see effect_count.
    if policy == "conservative":
        return [("recover:C:block", replace(state, phase="BLOCKED", trace=ts + ("RECOVER:C:block",)))]
    # aggressive: blind retry, applied identically regardless of hidden world
    return [("recover:C:blind-retry", replace(state, phase="ACKED", effect_count=state.effect_count + 1, trace=ts + ("RECOVER:C:blind-retry",)))]


def _transitions(state: AbstractState, tier: Tier, policy: str, allow_dup: bool, allow_revoke: bool) -> Iterator[tuple[str, AbstractState]]:
    ts = state.trace
    p = state.phase

    if p == "NOT_STARTED":
        yield ("begin", replace(state, phase="INTENT", trace=ts + ("INTENT",)))
        return

    if p == "INTENT":
        yield ("call:no-crash", replace(state, phase="CALLED", effect_count=state.effect_count + 1, trace=ts + ("CALL",)))
        # crash between call attempt and ack -- two indistinguishable worlds:
        yield ("call:crash:executed", replace(state, phase="AMBIGUOUS", effect_count=state.effect_count + 1, trace=ts + ("CALL", "CRASH")))
        yield ("call:crash:not-executed", replace(state, phase="AMBIGUOUS", effect_count=state.effect_count, trace=ts + ("CALL-LOST", "CRASH")))
        if allow_revoke and not state.revoked_once:
            yield ("revoke", replace(state, cap_current_epoch=state.cap_current_epoch + 1, revoked_once=True, trace=ts + ("REVOKE",)))
        return

    if p in ("CALLED", "AMBIGUOUS"):
        if p == "CALLED":
            yield ("ack", replace(state, phase="ACKED", trace=ts + ("ACK",)))
        else:
            for label, nxt in _recover_from_ambiguous(state, tier, policy):
                yield (label, nxt)
        if allow_dup:
            dup_delta = 0 if tier == Tier.A_KEYED else 1  # only Tier A dedups a raw redelivery
            yield ("duplicate_delivery", replace(state, effect_count=state.effect_count + dup_delta, trace=ts + ("DUP",)))
        if allow_revoke and not state.revoked_once:
            yield ("revoke", replace(state, cap_current_epoch=state.cap_current_epoch + 1, revoked_once=True, trace=ts + ("REVOKE",)))
        return

    if p == "ACKED":
        if state.cap_current_epoch != state.cap_epoch_used:
            yield ("commit_decision:blocked", replace(state, phase="BLOCKED", trace=ts + ("BLOCKED:revoked",)))
        else:
            yield ("commit_decision:committed", replace(state, phase="COMMITTED", trace=ts + ("COMMITTED",)))
        return

    # COMMITTED / BLOCKED are terminal -- no outgoing transitions


def explore(tier: Tier, policy: str, depth: int, allow_dup: bool = True, allow_revoke: bool = True) -> ExploreResult:
    result = ExploreResult(tier=tier.value, policy=policy)
    start = AbstractState("NOT_STARTED", 0, 0, 0, False, ())
    stack: list[tuple[AbstractState, int]] = [(start, 0)]

    while stack:
        state, d = stack.pop()
        if state.phase == "COMMITTED":
            result.terminal_committed += 1
            if state.effect_count != 1:
                result.i1_counterexamples.append(state.trace + (f"effect_count={state.effect_count}",))
            if state.cap_current_epoch != state.cap_epoch_used:
                result.i2_counterexamples.append(state.trace + ("committed-after-revoke",))
            continue
        if state.phase == "BLOCKED":
            result.terminal_blocked += 1
            continue
        if d >= depth:
            continue  # depth bound reached without a terminal event -- not a counterexample, just unexplored tail
        for _label, nxt in _transitions(state, tier, policy, allow_dup, allow_revoke):
            stack.append((nxt, d + 1))

    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tier", choices=["a", "b", "c"], default=None)
    parser.add_argument("--policy", choices=["conservative", "aggressive"], default="conservative")
    parser.add_argument("--depth", type=int, default=10)
    parser.add_argument("--all", action="store_true", help="run all tiers x both C policies")
    parser.add_argument("--no-dup", action="store_true", help="disable raw duplicate-delivery branching (isolate the crash-only case)")
    parser.add_argument("--no-revoke", action="store_true", help="disable revocation branching")
    args = parser.parse_args()
    allow_dup = not args.no_dup
    allow_revoke = not args.no_revoke

    tier_map = {"a": Tier.A_KEYED, "b": Tier.B_QUERYABLE, "c": Tier.C_OPAQUE}

    jobs: list[tuple[Tier, str]] = []
    if args.all:
        jobs = [(Tier.A_KEYED, "n/a"), (Tier.B_QUERYABLE, "n/a"), (Tier.C_OPAQUE, "conservative"), (Tier.C_OPAQUE, "aggressive")]
    else:
        tier = tier_map[args.tier] if args.tier else Tier.C_OPAQUE
        jobs = [(tier, args.policy if tier == Tier.C_OPAQUE else "n/a")]

    for tier, policy in jobs:
        res = explore(tier, policy, args.depth, allow_dup=allow_dup, allow_revoke=allow_revoke)
        print(f"\n=== tier={res.tier} policy={res.policy} depth={args.depth} ===")
        print(f"terminal COMMITTED: {res.terminal_committed}, terminal BLOCKED: {res.terminal_blocked}")
        print(f"I1 counterexamples: {len(res.i1_counterexamples)}")
        for tr in res.i1_counterexamples[:3]:
            print("  ", " -> ".join(tr))
        print(f"I2 counterexamples: {len(res.i2_counterexamples)}")
        for tr in res.i2_counterexamples[:3]:
            print("  ", " -> ".join(tr))


if __name__ == "__main__":
    main()
