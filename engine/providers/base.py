"""Provider abstraction — one interface for every model backend Odin can use.

A *provider* is "where a generation call runs": the Claude CLI, a local Odin
model on Ollama, or (later) your fine-tuned Odin weights. The rest of the engine
(`generate.py`) never talks to a backend directly — it calls `_run(prompt, …)`,
which dispatches to the active provider through this interface.

Contract (`Provider.complete`):
  • input  — a fully-assembled prompt string + the usual run controls.
  • output — the model's raw text (the caller extracts JSON from it).
  • errors — raise `generate.Paused` for transient/resumable trouble (network,
             rate/usage limits) and `generate.Cancelled` when `job` is stopped;
             any other failure is a hard error. Import those lazily to avoid a
             circular import (generate → providers → generate).
"""
from dataclasses import dataclass


@dataclass
class LLMResult:
    """What a raw completion returned, with the usage a dashboard can log.

    Local models report token counts but no dollar cost (cost=0.0); the Claude
    CLI reports both. Fields are optional so a bare provider can fill only text.
    """
    text: str
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    ms: int = 0


class Provider:
    """Base class for all backends. Subclasses set `name` and implement the two
    methods below; `status()` is a ready-made health blob for the API."""

    name = "base"

    def available(self) -> bool:
        """True when this backend can serve a request right now (binary present,
        server reachable, model pulled). Cheap enough to call per-request."""
        raise NotImplementedError

    def complete(self, prompt: str, *, model: str | None = None,
                 timeout: int = 600, job=None, stage: str = "llm") -> str:
        """Run one completion and return the model's raw text. See module docstring
        for the error contract."""
        raise NotImplementedError

    def status(self) -> dict:
        """Small serialisable health/description blob for `/api/providers`."""
        try:
            ok = self.available()
        except Exception:
            ok = False
        return {"name": self.name, "available": ok, "label": getattr(self, "label", self.name)}
