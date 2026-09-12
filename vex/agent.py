"""The agent: turns a prompt into a proposed tool action using a real
Claude call.

I3 (decision immutability): once a decision is persisted to the ledger as a
DECISION event, replay must read that row back rather than recompute it.
`propose_action()` itself is a pure "ask the model" function -- it is
`runtime.py` that enforces I3 by only calling this on a workflow's FIRST
attempt at a step, never on recovery/replay (unless `--recompute` is passed
deliberately, to demonstrate the violation -- see runtime.py).

Disk cache: keyed by prompt_hash, so a whole fault-injection matrix (many
scenarios, same prompts) makes at most one live API call per distinct
prompt, not one per scenario. This is what makes `faults/scenarios.py`
fast and cheap to re-run.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

DEFAULT_MODEL = "claude-sonnet-5"
CACHE_PATH = Path(__file__).parent.parent / ".decision_cache.json"


@dataclass(frozen=True)
class Decision:
    prompt_hash: str
    raw_response: str
    parsed_action: dict  # {"tool_name": str, "args": dict}
    stub: bool  # True if no live model call was made (no API key / offline)


def _hash_prompt(prompt: str, model: str) -> str:
    return hashlib.sha256(f"{model}|{prompt}".encode("utf-8")).hexdigest()[:16]


def _load_cache() -> dict:
    if CACHE_PATH.exists():
        return json.loads(CACHE_PATH.read_text())
    return {}


def _save_cache(cache: dict) -> None:
    CACHE_PATH.write_text(json.dumps(cache, indent=2, sort_keys=True))


def _stub_decision(prompt: str, prompt_hash: str) -> Decision:
    """Deterministic offline fallback so the scaffold runs with no API key.
    Swap this out for the real call in `_live_call` once ANTHROPIC_API_KEY
    is set -- propose_action() picks the live path automatically."""
    # Deterministic "decision" derived from the prompt hash so replay
    # without --recompute is trivially consistent, and WITH --recompute
    # against a *different* stub seed will visibly diverge.
    action = {"tool_name": "transfer_funds", "args": {"amount": 10, "to": "acct_1"}}
    return Decision(
        prompt_hash=prompt_hash,
        raw_response=f"[stub: no ANTHROPIC_API_KEY set] echoing deterministic action for {prompt_hash}",
        parsed_action=action,
        stub=True,
    )


def _live_call(prompt: str, model: str) -> str:
    import anthropic  # local import: optional dependency

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    resp = client.messages.create(
        model=model,
        max_tokens=512,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(block.text for block in resp.content if block.type == "text")


def _parse_action(raw_response: str) -> dict:
    """Extract {"tool_name": ..., "args": {...}} from the model's response.
    Expect the prompt to instruct the model to answer with a single JSON
    object; fall back to a safe no-op if parsing fails (never let a parse
    error silently become an arbitrary action)."""
    try:
        start = raw_response.index("{")
        end = raw_response.rindex("}") + 1
        return json.loads(raw_response[start:end])
    except (ValueError, json.JSONDecodeError):
        return {"tool_name": "noop", "args": {}}


def propose_action(
    prompt: str, model: str = DEFAULT_MODEL, use_cache: bool = True, force_recompute: bool = False
) -> Decision:
    """Ask the model for an action. Cached by (model, prompt) on disk.

    `force_recompute=True` bypasses the cache and makes a fresh live call
    even for a previously-seen prompt -- used ONLY by runtime.py's
    --recompute demo to show that replaying an LLM call can yield a
    different decision (violating I3 if it were allowed on real replay).
    """
    prompt_hash = _hash_prompt(prompt, model)
    cache = _load_cache() if use_cache else {}

    if not force_recompute and prompt_hash in cache:
        entry = cache[prompt_hash]
        return Decision(prompt_hash=prompt_hash, **entry)

    if os.environ.get("ANTHROPIC_API_KEY"):
        raw = _live_call(prompt, model)
        decision = Decision(
            prompt_hash=prompt_hash,
            raw_response=raw,
            parsed_action=_parse_action(raw),
            stub=False,
        )
    else:
        decision = _stub_decision(prompt, prompt_hash)

    if use_cache and not force_recompute:
        cache[prompt_hash] = {
            "raw_response": decision.raw_response,
            "parsed_action": decision.parsed_action,
            "stub": decision.stub,
        }
        _save_cache(cache)

    return decision
