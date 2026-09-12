"""Shared tool interface.

Every tier is coded with EXPLICIT, honest semantics -- including its failure
and duplication behavior. The FAQ in the briefing is direct about this: "a
mock that always behaves perfectly cannot substantiate recovery claims."
Each tier below can genuinely misbehave (double-charge, double-append) when
called in a way its guarantee doesn't cover; that is the point.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

from ..protocol import Tier


@dataclass
class ToolCallResult:
    status: str            # "ok" | "error"
    effect_id: str
    duplicate: bool        # True iff the tool itself detected/prevented a dup
    receipt: Any = None    # opaque evidence the tool returns (tier-dependent)


class Tool(ABC):
    tier: Tier

    def __init__(self) -> None:
        # `side_effects` is the ground truth of what actually happened in
        # the "external world" -- the checker inspects this directly to
        # verify I1, independent of what the runtime *believes* happened.
        self.side_effects: list[str] = []  # list of effect_ids actually applied

    @abstractmethod
    def call(self, effect_id: str, args: dict) -> ToolCallResult:
        """Perform the side effect. May be called more than once for the
        same effect_id under fault injection -- how that plays out is
        exactly what distinguishes the tiers."""

    def query(self, effect_id: str) -> Optional[bool]:
        """Ask whether an effect already happened. Returns True/False if
        the tool can answer, None if it cannot (Tier C always returns None;
        Tier B may return None to simulate an availability gap, e.g. during
        a partition)."""
        return None

    def committed_count(self, effect_id: str) -> int:
        """How many times this exact effect_id actually landed. Ground
        truth for the checker's I1 verification."""
        return self.side_effects.count(effect_id)
