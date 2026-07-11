"""Local Odin model provider — runs generation on a local Ollama server.

Today it drives a stock **Qwen** model (`qwen2.5-coder:14b` by default); when you
later fine-tune your own Odin weights, publish them to Ollama and point
`ODIN_LOCAL_MODEL` at the new tag — nothing else changes.

Design notes:
  • stdlib only (urllib) — no extra dependencies.
  • streams Ollama's JSONL response so a Stop (`job.cancel()`) interrupts an
    in-flight generation promptly, and so we can enforce a wall-clock deadline.
  • asks Ollama for `format=json`, which constrains the model to emit valid JSON —
    exactly what every engine stage (shell / section / repair) needs.
  • records real token usage to the metrics log (cost is 0 — local & free).
"""
import json
import time
import urllib.error
import urllib.request

from . import config


class LocalOdinProvider:
    name = "local"
    label = "Local Odin model (Ollama)"

    def __init__(self):
        self.host = config.OLLAMA_HOST
        self.model = config.LOCAL_MODEL
        self._probe = (0.0, False)   # (checked_at, ok) — TTL-cached availability

    # ── availability (TTL-cached so it's cheap per request) ──────────────────
    def _pull_tags(self):
        req = urllib.request.Request(f"{self.host}/api/tags")
        with urllib.request.urlopen(req, timeout=2) as r:
            return json.loads(r.read().decode("utf-8")).get("models", [])

    def available(self) -> bool:
        """Ollama reachable AND the configured model is pulled. Cached for
        config.PROBE_TTL seconds to avoid hammering the server."""
        now = time.time()
        checked, ok = self._probe
        if now - checked < config.PROBE_TTL:
            return ok
        ok = False
        try:
            names = {m.get("name", "") for m in self._pull_tags()}
            # accept an exact tag or the same model minus an explicit ':latest'
            ok = self.model in names or f"{self.model}:latest" in names or any(
                n.split(":", 1)[0] == self.model.split(":", 1)[0] for n in names)
        except Exception:
            ok = False
        self._probe = (now, ok)
        return ok

    def status(self) -> dict:
        try:
            ok = self.available()
        except Exception:
            ok = False
        return {"name": self.name, "label": self.label, "available": ok,
                "host": self.host, "model": self.model}

    # ── completion (streamed, cancellable, deadline-bounded) ─────────────────
    def complete(self, prompt: str, *, model: str | None = None,
                 timeout: int = None, job=None, stage: str = "llm") -> str:
        # Lazy import: generate imports this package, so import it back only at
        # call time to avoid a circular import at module load.
        import generate as gen
        try:
            import metrics
        except Exception:
            metrics = None

        if job:
            job.check()
        timeout = timeout or config.LOCAL_TIMEOUT
        use_model = model_to_tag(model) or self.model
        body = json.dumps({
            "model": use_model,
            "prompt": prompt,
            "stream": True,
            "format": "json",       # force well-formed JSON out of the local model
            "options": config.LOCAL_OPTIONS,
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.host}/api/generate", data=body,
            headers={"Content-Type": "application/json"})

        t0 = time.time()
        parts, in_tok, out_tok = [], 0, 0
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                for raw in resp:                       # one JSON object per line
                    if job and job.cancelled():        # Stop → drop the connection
                        raise gen.Cancelled()
                    if time.time() - t0 > timeout:
                        raise TimeoutError(f"local model exceeded {timeout}s")
                    line = raw.decode("utf-8").strip()
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("error"):
                        raise RuntimeError(f"ollama error: {chunk['error']}")
                    parts.append(chunk.get("response", ""))
                    if chunk.get("done"):
                        in_tok = int(chunk.get("prompt_eval_count", 0) or 0)
                        out_tok = int(chunk.get("eval_count", 0) or 0)
        except (urllib.error.URLError, ConnectionError) as e:
            # Ollama down / dropped → transient + resumable (mirrors the CLI path).
            raise gen.Paused("network connection") from e

        if job and job.cancelled():
            raise gen.Cancelled()

        if metrics:
            try:
                metrics.record(stage, usage={"input_tokens": in_tok, "output_tokens": out_tok},
                               cost=0.0, ms=int((time.time() - t0) * 1000),
                               provider="local", local_model=use_model)
            except Exception:
                pass
        return "".join(parts)


def model_to_tag(model: str | None) -> str | None:
    """Map a UI model choice to a local tag. The frontend's Claude tiers
    (sonnet/opus/haiku/'') don't name a local model, so ignore them and let the
    provider fall back to its configured default. A value that looks like an
    Ollama tag (contains ':' or a known family) is passed through."""
    if not model:
        return None
    m = model.strip().lower()
    if m in ("sonnet", "opus", "haiku", "default", "claude"):
        return None
    return model
