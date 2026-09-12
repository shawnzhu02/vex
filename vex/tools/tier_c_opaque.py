"""Tier C: no idempotency key, no post-hoc query, non-idempotent side
effect (e.g. "send exactly this email", "fire this webhook"). This is the
tier the impossibility result targets: after a crash between CALLED and
ACKED, nothing -- not the runtime, not the tool -- can tell whether the
effect happened. See FINDINGS.md, Theorem 1.
"""
from __future__ import annotations

from typing import Optional

from ..protocol import Tier
from .base import Tool, ToolCallResult


class TierCOpaqueTool(Tool):
    tier = Tier.C_OPAQUE

    def call(self, effect_id: str, args: dict) -> ToolCallResult:
        # Always honestly applied, no record kept anywhere queryable.
        self.side_effects.append(effect_id)
        return ToolCallResult(status="ok", effect_id=effect_id, duplicate=False, receipt=None)

    def query(self, effect_id: str) -> Optional[bool]:
        return None  # unconditionally unanswerable -- that is the tier
