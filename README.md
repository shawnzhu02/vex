# vex — verifiable execution for distributed AI systems

Cloud AI track submission. Full claim, invariants, failure model, proof, and evidence: **`FINDINGS.md`**.
This file is just setup + reproduction.

## Setup

```
pip install -r requirements.txt        # anthropic + pytest; core needs neither
export ANTHROPIC_API_KEY=sk-...        # optional -- omit to run entirely on the offline stub agent
```

Runs with zero setup and zero API key: `vex/agent.py` falls back to a deterministic stub decision
when `ANTHROPIC_API_KEY` is unset, so the whole matrix below is reproducible offline.

## One command to reproduce every table in FINDINGS.md

```
python -m vex.report.generate
```

This runs the full fault x tier matrix (`vex/faults/scenarios.py`) and the exhaustive explorer
(`vex/checker/explore.py`) fresh, and rewrites the `<!-- GENERATED:BEGIN -->...END -->` block in
`FINDINGS.md` in place.

## Running the pieces individually

```
# Fault x tier matrix (empirical evidence)
python -m vex.faults.scenarios --all

# Exhaustive state-space explorer (model evidence) -- confirms Theorem 1 by search
python -m vex.checker.explore --tier c --policy conservative --depth 10 --no-dup --no-revoke
python -m vex.checker.explore --tier c --policy aggressive   --depth 10 --no-dup --no-revoke
python -m vex.checker.explore --all --depth 10   # everything, dup+revoke included

# Negative controls -- confirm the checker actually catches a broken runtime
python -m tests.test_negative_controls          # no pytest required
pytest tests/ -v                                 # if pytest is installed
```

## Real kill-test (not simulated)

To go beyond `SimulatedCrash` and actually `SIGKILL` the process:

```python
# process_a.py -- run, then kill -9 it after it prints "CALLED, about to crash"
from vex.ledger import Ledger
from vex.capability import CapabilityStore
from vex.runtime import Runtime
from vex.tools import TierCOpaqueTool

ledger = Ledger("kill_test.db")
tool = TierCOpaqueTool()
caps = CapabilityStore()
rt = Runtime(ledger, tool, caps, "cap1")
rt.run_step("wf-real-kill", 0, "prompt (stub agent is fine)")
```

```python
# process_b.py -- run after killing process_a mid-step
from vex.ledger import Ledger
from vex.capability import CapabilityStore
from vex.runtime import Runtime
from vex.tools import TierCOpaqueTool

tool = TierCOpaqueTool()   # NOTE: a real external tool would need its own
                            # persistence to survive the kill; here the
                            # "tool" is in-process, so this specific script
                            # demonstrates the ledger-recovery half only --
                            # see FINDINGS.md's assumptions section.
caps = CapabilityStore()
ledger = Ledger("kill_test.db")
rt = Runtime(ledger, tool, caps, "cap1")
print(rt.recover_step("wf-real-kill", 0))
```

## Layout

```
vex/
  ledger.py       append-only SQLite (WAL) event log -- the schema everything else reads
  protocol.py     effect_id derivation, Tier/Classification/Outcome/FaultPoint enums
  capability.py   capability tokens with an epoch counter
  runtime.py      the INTENT -> CALLED -> ACKED -> COMMITTED state machine + I4 recovery classifier
  agent.py        real Claude call (or offline stub) -> persisted decision, disk-cached by prompt hash
  tools/          the three guarantee tiers, each with EXPLICIT, honest failure semantics
  faults/         deterministic crash-and-recover primitives + the 8-fault-point x 3-tier scenario matrix
  checker/
    invariants.py   checks I1-I4 + progress against a finished ledger + tool ground truth
    explore.py      exhaustive bounded DFS over an abstracted transition relation; finds/refutes
                    counterexamples for Theorem 1
  report/         regenerates FINDINGS.md's tables from fresh runs
tests/
  test_negative_controls.py   breaks the runtime 3 ways; asserts the checker catches each
FINDINGS.md       the graded artifact: claim, contract, proof, evidence, assumptions, limits
CHANGELOG-understanding.md   what changed at each checkpoint (paste into checkpoint submissions)
```

## Checkpoint schedule (ET)

| When | Target |
|---|---|
| Sat 22:00 | Invariants + failure model written; Tier A happy path; injector firing one fault |
| Sun 10:00 | All three tiers; hard crash case handled; I1/I2 auto-checked; first evidence row |
| Sun 22:00 | Full matrix; explorer counterexample found; impossibility proof drafted; I3 divergence demo |
| Mon 10:00 | FINDINGS.md complete; clean-clone repro verified; inspector renders a traced ledger |
| Mon 12:00 | Final submission |
