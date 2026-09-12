"""Capability tokens with an epoch counter.

I2 (authorization freshness): no effect is committed unless a capability
valid *at commit-decision time* authorized it. Revoking a capability bumps
its epoch; because effect_id folds in capability_epoch (protocol.py), any
retry issued under the old epoch computes a different effect_id and is
refused by the tool tiers rather than silently honored.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Capability:
    name: str
    epoch: int = 0
    revoked: bool = False

    def revoke(self) -> None:
        """Revoke the current epoch. Anything authorized under the old
        epoch becomes stale; a fresh capability (epoch+1) must be issued
        to authorize further steps."""
        self.revoked = True
        self.epoch += 1

    def reissue(self) -> None:
        self.revoked = False

    def check(self) -> bool:
        return not self.revoked


@dataclass
class CapabilityStore:
    """Tracks capabilities by name for a workflow run."""

    _caps: dict[str, Capability] = field(default_factory=dict)

    def get_or_create(self, name: str) -> Capability:
        if name not in self._caps:
            self._caps[name] = Capability(name=name)
        return self._caps[name]

    def revoke(self, name: str) -> None:
        self.get_or_create(name).revoke()

    def current_epoch(self, name: str) -> int:
        return self.get_or_create(name).epoch

    def is_valid(self, name: str, epoch: int) -> bool:
        """I2 check: the capability at `epoch` must still be the current,
        non-revoked epoch at commit-decision time."""
        cap = self.get_or_create(name)
        return (not cap.revoked) and cap.epoch == epoch
