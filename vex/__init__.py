"""vex — verifiable execution for distributed AI systems.

A small runtime that drives an agent's tool calls through an append-only
ledger (INTENT -> EXECUTE -> COMMIT), and refuses to promise more than the
tool's declared guarantee tier allows.

See FINDINGS.md for the correctness contract (I1-I4), failure model, and
the impossibility result for Tier C tools.
"""
