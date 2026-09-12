# vex — Ambiguity-Typed Effects for a Single-Agent Runtime

**Track:** Cloud AI — East v. West AllStar Hack, Sep 12–14 2026
**Question:** Under a precisely stated crash-recovery failure model, which tool-guarantee
property is *necessary and sufficient* for a single agent's committed effects to be exactly-once —
and what is the right thing to do when a tool doesn't have it?

## The claim

Exactly-once committed effects are achievable **only** as a function of a declared property of
the external tool (its guarantee *tier*), never purely of the runtime. We define three tiers,
build a runtime that enforces exactly the guarantee its tier allows (never more), and prove the
weakest tier (`C_OPAQUE`: no idempotency key, no post-hoc query, non-idempotent side effect) makes
exactly-once **impossible** under a crash between the external call and its acknowledgment. We
deliver the matching weaker guarantee: at-most-once, with a typed `UNDECIDABLE` block carrying the
exact reconciliation evidence a cooperating service would need to supply.

## Correctness contract

- **I1 — No duplicate committed effect.** For every `(workflow_id, step_index)` there is at most
  one `COMMITTED` effect in the external world.
- **I2 — Authorization freshness.** No effect is committed unless a capability valid *at
  commit-decision time* authorized it. A capability epoch bump invalidates in-flight retries.
- **I3 — Decision immutability.** A persisted LLM decision is never recomputed on replay; replay
  never yields a second distinct authorized action for the same step.
- **I4 — Ambiguity is typed, never guessed.** After a crash in the call/ack window, the runtime
  classifies the step as `SAFE_RETRY`, `RECONCILABLE`, or `UNDECIDABLE` — `UNDECIDABLE` blocks
  rather than resolving.
- **Progress.** Every step reaches `COMMITTED`, `COMPENSATED`, or `BLOCKED(reason)` — never
  silently stalls.

## Failure model

Crash-recovery (fail-stop, durable storage, no Byzantine actors); asynchronous network with
duplication and reordering; unbounded but detectable partitions; capability revocation at
arbitrary points; LLM responses nondeterministic across identical prompts.

## The mechanism: `effect_id`

```
effect_id = SHA256(workflow_id || step_index || canonical_json(args) || capability_epoch)
```

Deterministic across replay (so a Tier-A/B tool can dedup on it — I1), and capability-epoch
sensitive (so a retry issued after revocation computes a *different* effect_id and is refused
rather than silently honored as the original authorized action — I2). One derivation makes both
invariants compose. See `vex/protocol.py`.

## The three tiers (`vex/tools/`)

| Tier | Property | Achievable guarantee |
|---|---|---|
| `A_KEYED` | tool honors an idempotency key server-side | exactly-once, always |
| `B_QUERYABLE` | no key, but tool can be asked "did `effect_id` already happen?" | exactly-once, after reconciliation (costs an availability gap if the query channel is down) |
| `C_OPAQUE` | no key, no query, non-idempotent | **impossible** — see Theorem 1 |

## Theorem 1 (impossibility for Tier C)

**Claim.** For a `C_OPAQUE` tool, no recovery policy that is a function of the runtime's
observable state can guarantee exactly-once committed effects across a crash between the external
call and its acknowledgment.

**Proof sketch.** Let the ledger state at the moment of crash be `S` = `{INTENT written, CALLED
written, no ACKED}`. Consider two executions that reach exactly this ledger state `S`: World E,
in which the tool's side effect already fired before the crash, and World N, in which it did not
(e.g. the request was lost in flight). By construction, `S` is bit-identical in both worlds — the
tool offers no key and no query, so nothing distinguishes them from the runtime's perspective.
A recovery policy is a (deterministic) function of the observable ledger state, so it makes the
*same* decision in both worlds:

- If the policy retries: World E ends with the effect applied twice (`effect_count = 2`) —
  **I1 violated**.
- If the policy refuses to retry (blocks): World N never converges to `COMMITTED` — the workflow
  loses availability precisely when it could have safely proceeded.

No third option exists without new information (a key, a query, or an external oracle), so
exactly-once is impossible for this tier under this failure model. ∎

**Confirmed by exhaustive search**, not just the hand proof: `vex/checker/explore.py` encodes the
crash point as one observable phase (`AMBIGUOUS`) concealing both hidden worlds, and a bounded DFS
finds a concrete counterexample trace for the "aggressive" (always retry) policy and zero
counterexamples for the "conservative" (always block) policy — see the generated table below.

## The weaker guarantee we deliver

At-most-once + a typed `BLOCKED(reason="undecidable_tier_c")` receipt carrying exactly the
evidence a cooperating service would need to supply (a durable record keyed by `effect_id`, or an
idempotency key) to convert itself into Tier A or B. This is the "impossibility result paired with
a useful weaker guarantee" pattern.

## What "exactly-once" means here (the FAQ's required disambiguation)

This guarantee concerns **committed effects observed via the tool's own record** (ground truth:
`Tool.side_effects`), not request processing (we never claim a single HTTP request was sent) and
not an assumption about the tool's internal state beyond what it can report. A Tier-C tool that
executes an effect we never learn about is, by definition, unverifiable from the runtime's side —
that limit is exactly Theorem 1.

## Assumptions

1. Fail-stop crashes only (no Byzantine tool behavior, no bit-flip corruption of the ledger).
2. `Ledger.append()` fsyncs before returning (`PRAGMA synchronous=FULL`) — this is what lets
   recovery always see a step that began.
3. INTENT is durably written before any external call is issued.
4. A capability's epoch is the sole source of truth for authorization freshness; we do not model
   a capability service that is itself partitioned from the runtime.
5. Tool tier is declared by the tool; `checker/invariants.py` verifies compliance rather than
   trusting the label (a Tier-A tool that fails to dedup is caught, not assumed correct).

## Explicitly out of scope

Byzantine tools, multi-agent coordination, cross-tool distributed transactions, verifying the
*content* of the model's decision (this work separates execution correctness from decision
truth — see the FAQ), automatic compensation after a Tier-C revoke-after-execute ("the honest
corner": a revoked-but-already-executed Tier-C effect is correctly `BLOCKED` from being marked
`COMMITTED`, but the real-world effect is not undone — that requires a compensating transaction,
which we do not implement), and real cloud deployment.

## Next experiment

Model a fourth tier — "compensable": non-idempotent but pairable with a compensating action — and
extend the state machine with a `COMPENSATED` path exercised by the checker, to see whether it
recovers availability for the Tier-C case without reintroducing an I1 risk window during the
compensation itself.

## Evidence

Regenerate everything below with:

```
python -m vex.report.generate
```

<!-- GENERATED:BEGIN -->

### Fault x tier matrix (empirical, from `faults/scenarios.py::run_matrix()`)

| Tier | Fault point | Outcome | Classification | Ground-truth effects | I1 holds |
|---|---|---|---|---|---|
| A_KEYED | BEFORE_INTENT_FSYNC | COMMITTED | - | 1 | True |
| A_KEYED | AFTER_INTENT_BEFORE_CALL | COMMITTED | SAFE_RETRY | 1 | True |
| A_KEYED | AFTER_CALL_BEFORE_ACK | COMMITTED | SAFE_RETRY | 1 | True |
| A_KEYED | AFTER_ACK_BEFORE_COMMIT | COMMITTED | SAFE_RETRY | 1 | True |
| A_KEYED | REVOKE_MID_FLIGHT | BLOCKED | - | - | True |
| A_KEYED | DUPLICATE_DELIVERY | - | - | 1 | True |
| A_KEYED | REORDERED_ACK | - | - | 1 | True |
| B_QUERYABLE | BEFORE_INTENT_FSYNC | COMMITTED | - | 1 | True |
| B_QUERYABLE | AFTER_INTENT_BEFORE_CALL | COMMITTED | SAFE_RETRY | 1 | True |
| B_QUERYABLE | AFTER_CALL_BEFORE_ACK | COMMITTED | RECONCILABLE | 1 | True |
| B_QUERYABLE | AFTER_ACK_BEFORE_COMMIT | COMMITTED | SAFE_RETRY | 1 | True |
| B_QUERYABLE | REVOKE_MID_FLIGHT | BLOCKED | - | - | True |
| B_QUERYABLE | DUPLICATE_DELIVERY | - | - | 2 | False |
| B_QUERYABLE | REORDERED_ACK | - | - | 2 | False |
| C_OPAQUE | BEFORE_INTENT_FSYNC | COMMITTED | - | 1 | True |
| C_OPAQUE | AFTER_INTENT_BEFORE_CALL | COMMITTED | SAFE_RETRY | 1 | True |
| C_OPAQUE | AFTER_CALL_BEFORE_ACK | BLOCKED | UNDECIDABLE | 1 | True |
| C_OPAQUE | AFTER_ACK_BEFORE_COMMIT | COMMITTED | SAFE_RETRY | 1 | True |
| C_OPAQUE | REVOKE_MID_FLIGHT | BLOCKED | - | - | True |
| C_OPAQUE | DUPLICATE_DELIVERY | - | - | 2 | False |
| C_OPAQUE | REORDERED_ACK | - | - | 2 | False |
| B_QUERYABLE | DURING_PARTITION | COMMITTED | - | 1 | True |

### Exhaustive state-space exploration (model evidence, from `checker/explore.py`)

| Tier | Policy | Terminal COMMITTED | Terminal BLOCKED | I1 counterexamples | I2 counterexamples |
|---|---|---|---|---|---|
| A_KEYED | n/a | 21 | 81 | 0 | 0 |
| B_QUERYABLE | n/a | 21 | 81 | 6 | 0 |
| C_OPAQUE | conservative | 7 | 113 | 6 | 0 |
| C_OPAQUE | aggressive | 21 | 81 | 19 | 0 |

Crash-only isolation (duplicate-delivery and revocation disabled), Tier C:

| Policy | Terminal COMMITTED | Terminal BLOCKED | I1 counterexamples | Example counterexample trace |
|---|---|---|---|---|
| conservative | 1 | 2 | 0 | `(none)` |
| aggressive | 3 | 0 | 1 | `INTENT -> CALL -> CRASH -> RECOVER:C:blind-retry -> COMMITTED -> effect_count=2` |

<!-- GENERATED:END -->

## Reproduction

See `README.md` for the one-command setup and the negative controls (`tests/`) that confirm the
checker actually catches a broken runtime, not just a correct one.
