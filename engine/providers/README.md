# engine/providers — model backends ("where generation runs")

Odin's engine never calls a model directly. Every LLM step goes through
`generate._run(prompt, …)`, which dispatches to the **active provider** defined
here. That keeps the pipeline (shell → sections → repair → validate) identical no
matter which backend produces the text.

## Files

| File | Role |
|------|------|
| `base.py` | `Provider` interface + `LLMResult`. The contract every backend implements. |
| `claude.py` | **Claude** backend — the default. Thin adapter over `generate._run_claude` (the proven CLI path stays in `generate.py`). |
| `local.py` | **Local Odin model** — talks to a local **Ollama** server (Qwen today). stdlib-only, streamed, cancellable, JSON-mode. |
| `config.py` | Env-driven settings for the local backend (host, model, timeout, sampling). |
| `__init__.py` | Registry + `get()` / `available()` / `complete()` / `list_status()`. |

## How dispatch works

```
backend GenReq.provider ─▶ generate_deck(provider=…) ─▶ job.provider
                                                          │
                                   generate._run(job) ────┤ "claude" ─▶ _run_claude  (CLI)
                                                          └ "local"  ─▶ providers.complete("local", …) ─▶ Ollama
```

`job.provider` is set once per deck and shared by the concurrent section threads,
so a whole deck runs on one backend.

## Configure the local model

The defaults target a stock Ollama on `127.0.0.1:11434`. Override in `.env`:

```
ODIN_OLLAMA_HOST=http://127.0.0.1:11434
ODIN_LOCAL_MODEL=qwen2.5-coder:14b     # any pulled Ollama tag
ODIN_LOCAL_TIMEOUT=600
ODIN_LOCAL_TEMPERATURE=0.4
ODIN_LOCAL_NUM_CTX=8192
```

Pull a model first: `ollama pull qwen2.5-coder:14b`. Check availability at
`GET /api/providers`.

## Later: your fine-tuned Odin model

When you train your own weights, package them as an Ollama model
(`ollama create odin -f Modelfile`) and set `ODIN_LOCAL_MODEL=odin:latest`.
No engine code changes — the `local` provider already speaks Ollama. If you go a
different route (vLLM, llama.cpp server, an HTTP API), add a new file implementing
the `Provider` interface and register it in `__init__.py`.
