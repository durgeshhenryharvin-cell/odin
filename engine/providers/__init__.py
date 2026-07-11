"""Odin model providers — registry + dispatch.

One place that knows every generation backend. `generate._run` calls `complete()`
here; the backend API calls `available()` / `list_status()` to power the UI's
provider switch.

    from providers import complete, available, list_status
    text = complete("local", prompt, job=job)     # run on the local Odin model
    available("local")                             # is it ready right now?

Add a new backend by writing a class with the `Provider` interface (see
`base.py`) and registering it in `_REGISTRY` below.
"""
from .base import LLMResult, Provider          # noqa: F401 (re-exported)
from .claude import ClaudeProvider
from .local import LocalOdinProvider

# name → singleton instance. "claude" is the default; "local" is the Odin model.
_REGISTRY: dict[str, Provider] = {
    "claude": ClaudeProvider(),
    "local": LocalOdinProvider(),
}

DEFAULT = "claude"


def get(name: str | None):
    """Provider instance for `name` (falls back to the default), or None if the
    name is unknown."""
    return _REGISTRY.get((name or DEFAULT).strip().lower())


def available(name: str | None) -> bool:
    """True if the named provider can serve a request right now."""
    p = get(name)
    try:
        return bool(p and p.available())
    except Exception:
        return False


def complete(name: str | None, prompt: str, **kw) -> str:
    """Run one completion on the named provider and return raw text."""
    p = get(name)
    if p is None:
        raise RuntimeError(f"unknown model provider: {name!r}")
    return p.complete(prompt, **kw)


def list_status() -> list[dict]:
    """Health/description blob for every provider (for `/api/providers`)."""
    return [p.status() for p in _REGISTRY.values()]
