"""Tier B: no idempotency key -- calling twice genuinely performs the side
effect twice -- but the tool keeps its own durable record and can be asked
"did effect_id already happen?" after the fact. That query is the caller's
only defense against duplication: skip the retry if the answer is True.

The query channel can itself be temporarily unavailable (`partitioned`),
modeling the "characterize lost availability" requirement in the briefing:
Tier B buys correctness at the cost of blocking until the query channel is
reachable again, not by being always-on.
"""
from __future__ import annotations

from typing import Optional

from ..protocol import Tier
from .base import Tool, ToolCallResult


class TierBQueryableTool(Tool):
    tier = Tier.B_QUERYABLE

    def __init__(self) -> None:
        super().__init__()
        self._log: dict[str, ToolCallResult] = {}
        self.partitioned: bool = False  # fault injector flips this

    def call(self, effect_id: str, args: dict) -> ToolCallResult:
        # No server-side dedup: every call is honestly applied. If the
        # runtime calls twice for the same effect_id without querying
        # first, this tool WILL double-apply -- that is the point of the
        # tier, not a bug in the mock.
        self.side_effects.append(effect_id)
        result = ToolCallResult(
            status="ok", effect_id=effect_id, duplicate=False, receipt={"args": args}
        )
        self._log[effect_id] = result
        return result

    def query(self, effect_id: str) -> Optional[bool]:
        if self.partitioned:
            return None  # availability gap: honestly "don't know right now"
        return effect_id in self._log
