"""Tier A: the tool honors an idempotency key (our effect_id) and dedups
on it server-side. This is the only tier that can honestly promise
exactly-once committed effects under our failure model."""
from __future__ import annotations

from typing import Optional

from ..protocol import Tier
from .base import Tool, ToolCallResult


class TierAKeyedTool(Tool):
    tier = Tier.A_KEYED

    def __init__(self) -> None:
        super().__init__()
        self._receipts: dict[str, ToolCallResult] = {}

    def call(self, effect_id: str, args: dict) -> ToolCallResult:
        if effect_id in self._receipts:
            # Genuine server-side dedup: the side effect is NOT applied a
            # second time. Ground truth (`side_effects`) is untouched.
            cached = self._receipts[effect_id]
            return ToolCallResult(
                status=cached.status, effect_id=effect_id, duplicate=True, receipt=cached.receipt
            )
        self.side_effects.append(effect_id)
        result = ToolCallResult(
            status="ok", effect_id=effect_id, duplicate=False, receipt={"args": args}
        )
        self._receipts[effect_id] = result
        return result

    def query(self, effect_id: str) -> Optional[bool]:
        return effect_id in self._receipts
