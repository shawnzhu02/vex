"""Regenerates every data table inside FINDINGS.md from fresh runs. This IS
the reproduction command:

    python -m vex.report.generate

It rewrites everything between the `<!-- GENERATED:BEGIN -->` and
`<!-- GENERATED:END -->` markers in FINDINGS.md and leaves the surrounding
prose (the claim, the proof, the assumptions, the limits) untouched.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..checker.explore import explore
from ..protocol import Tier
from ..faults.scenarios import run_matrix

FINDINGS_PATH = Path(__file__).parent.parent.parent / "FINDINGS.md"
BEGIN_MARKER = "<!-- GENERATED:BEGIN -->"
END_MARKER = "<!-- GENERATED:END -->"


def _fault_matrix_table(rows: list[dict]) -> str:
    lines = [
        "| Tier | Fault point | Outcome | Classification | Ground-truth effects | I1 holds |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        if "fault_point" not in r:
            continue
        tier = r.get("tier", "-")
        fp = r["fault_point"]
        outcome = r.get("outcome") or r.get("outcome_after_heal") or "-"
        classification = r.get("classification", "-") or "-"
        effects = r.get("ground_truth_effect_count", "-")
        i1 = r.get("i1_holds", r.get("i2_holds", "-"))
        lines.append(f"| {tier} | {fp} | {outcome} | {classification} | {effects} | {i1} |")
    return "\n".join(lines)


def _explorer_table(depth: int = 10) -> str:
    lines = [
        "| Tier | Policy | Terminal COMMITTED | Terminal BLOCKED | I1 counterexamples | I2 counterexamples |",
        "|---|---|---|---|---|---|",
    ]
    jobs = [
        (Tier.A_KEYED, "n/a"),
        (Tier.B_QUERYABLE, "n/a"),
        (Tier.C_OPAQUE, "conservative"),
        (Tier.C_OPAQUE, "aggressive"),
    ]
    for tier, policy in jobs:
        res = explore(tier, policy, depth)
        lines.append(
            f"| {res.tier} | {res.policy} | {res.terminal_committed} | {res.terminal_blocked} "
            f"| {len(res.i1_counterexamples)} | {len(res.i2_counterexamples)} |"
        )

    isolated = []
    for policy in ("conservative", "aggressive"):
        r = explore(Tier.C_OPAQUE, policy, depth, allow_dup=False, allow_revoke=False)
        isolated.append((policy, r))

    lines.append("")
    lines.append("Crash-only isolation (duplicate-delivery and revocation disabled), Tier C:")
    lines.append("")
    lines.append("| Policy | Terminal COMMITTED | Terminal BLOCKED | I1 counterexamples | Example counterexample trace |")
    lines.append("|---|---|---|---|---|")
    for policy, r in isolated:
        example = " -> ".join(r.i1_counterexamples[0]) if r.i1_counterexamples else "(none)"
        lines.append(f"| {policy} | {r.terminal_committed} | {r.terminal_blocked} | {len(r.i1_counterexamples)} | `{example}` |")

    return "\n".join(lines)


def generate() -> str:
    rows = run_matrix()
    parts = [
        "### Fault x tier matrix (empirical, from `faults/scenarios.py::run_matrix()`)",
        "",
        _fault_matrix_table(rows),
        "",
        "### Exhaustive state-space exploration (model evidence, from `checker/explore.py`)",
        "",
        _explorer_table(),
    ]
    return "\n".join(parts)


def main() -> None:
    generated = generate()
    text = FINDINGS_PATH.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(BEGIN_MARKER) + r".*?" + re.escape(END_MARKER), re.DOTALL)
    replacement = f"{BEGIN_MARKER}\n\n{generated}\n\n{END_MARKER}"
    if pattern.search(text):
        text = pattern.sub(replacement, text)
    else:
        text += f"\n\n{replacement}\n"
    FINDINGS_PATH.write_text(text, encoding="utf-8")
    print(f"Regenerated tables in {FINDINGS_PATH}")


if __name__ == "__main__":
    main()
