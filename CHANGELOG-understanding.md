# What changed in our understanding

Checkpoints "accept the current state of your work, including incomplete models, derivations, or
designs. Explain what changed and where feedback would help." Paste the relevant entry into each
checkpoint submission.

## Pre-event scaffold (2026-09-11)

- Chose the contribution: a 3-tier tool-guarantee taxonomy + an impossibility proof for the
  weakest tier, rather than a general-purpose "reliable agent framework." Reasoning: the briefing
  explicitly rewards a negative result and explicitly penalizes an app-shaped submission with no
  sharp claim.
- Built the ledger schema, protocol (`effect_id` derivation), the three tool tiers, the
  crash-and-recover injector, the 8-point fault x 3-tier scenario matrix, an exhaustive abstract
  explorer, the invariant checker, and three negative controls -- all passing.
- **Where feedback would help:** whether the "compensable" fourth tier (mentioned as the Next
  Experiment in FINDINGS.md) is worth building this weekend or is scope creep given the 24h budget.
- One real bug caught and fixed during scaffolding, worth noting because it's exactly the kind of
  thing the checker is supposed to catch: `Runtime._decide_commit`'s new idempotency guard
  (added to stop a reordered/duplicate ack from producing two terminal events) initially treated
  a *temporary* `BLOCKED(reason=query_unavailable)` the same as a *permanent* block, which made
  the Tier-B partition-heal path get stuck in `BLOCKED` forever instead of reconciling once the
  query channel came back. Fixed by only short-circuiting on permanent block reasons. This is the
  best evidence so far that the checker/matrix combination does real work rather than confirming
  what we already believed.

## Sat 22:00 ET checkpoint

(fill in)

## Sun 10:00 ET checkpoint

(fill in)

## Sun 22:00 ET checkpoint

(fill in)

## Mon 10:00 ET checkpoint

(fill in)
