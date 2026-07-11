"""Local Odin model configuration — all env-driven, with working defaults for a
stock Ollama install. Nothing here is required; the defaults target a local
Ollama on the standard port serving a Qwen model.
"""
import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# Where the local model server lives. Ollama's default is 127.0.0.1:11434.
OLLAMA_HOST = os.environ.get("ODIN_OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")

# The model tag Ollama should run. Override once you build/pull your own Odin
# model (e.g. a fine-tune published as `odin:latest`).
LOCAL_MODEL = os.environ.get("ODIN_LOCAL_MODEL", "qwen2.5-coder:14b")

# Per-call ceiling (seconds). Local generation of a dense section can be slow on
# CPU; leave generous headroom.
LOCAL_TIMEOUT = _int("ODIN_LOCAL_TIMEOUT", 600)

# Ollama sampling / context options. num_ctx must fit our prompt + JSON output;
# a lower temperature keeps the structured JSON well-formed.
LOCAL_OPTIONS = {
    "temperature": _float("ODIN_LOCAL_TEMPERATURE", 0.4),
    # Larger context so the depth rubric + gold exemplar + curriculum grounding
    # all fit without squeezing the model's output. Qwen 14B supports 32k.
    "num_ctx": _int("ODIN_LOCAL_NUM_CTX", 16384),
}

# How long a cached availability probe stays fresh (seconds) — avoids pinging
# Ollama on every single request while still reflecting it going up/down.
PROBE_TTL = _int("ODIN_LOCAL_PROBE_TTL", 30)
