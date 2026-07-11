"""Claude provider — the default backend (the local `claude` CLI / subscription).

The canonical Claude call still lives in `generate._run_claude` (kept there,
byte-identical, so the proven path never moved). This class is a thin adapter so
the registry can describe and health-check Claude alongside the local model, and
so `providers.complete("claude", …)` works uniformly. It imports `generate`
lazily inside its methods to avoid a circular import at package load.
"""


class ClaudeProvider:
    name = "claude"
    label = "Claude AI (CLI)"

    def available(self) -> bool:
        try:
            import generate as gen
            return gen._CLI.exists()
        except Exception:
            return False

    def complete(self, prompt: str, *, model: str | None = None,
                 timeout: int = 600, job=None, stage: str = "llm") -> str:
        import generate as gen
        return gen._run_claude(prompt, timeout, model=model, job=job, stage=stage)

    def status(self) -> dict:
        return {"name": self.name, "label": self.label, "available": self.available()}
