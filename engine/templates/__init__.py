"""Odin v2 — template/engine library (pluggable slide formats).

Each "engine" is a Python module that exposes the Swiss IMR engine API — the same
slide builders (`new_prs`, `export_pdf`, the `s_*` functions), the `C_*` brand
colours, and the mutable `IMG_DIR` / `FELLOWSHIP` globals. Odin's render.py
drives WHICHEVER engine the user picks from the frontend dropdown, so the SAME
generated deck content can be rendered in any registered format.

To add a new template: drop a `<name>.py` file in THIS folder that mirrors that
API and (optionally) sets two module-level strings:

    ENGINE_LABEL       = "Human name shown in the dropdown"
    ENGINE_DESCRIPTION = "One-line description of the look"

It then appears in the dropdown automatically — no wiring. A file that fails to
import or is missing a required builder is silently skipped (never breaks the
dropdown). See README.md for the full contract.
"""
import importlib.util
import os
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent

# The engine selected when a deck/request names none. Every engine is a file in
# this folder, so a fresh checkout renders out of the box with no external
# dependency. Override with ODIN_DEFAULT_ENGINE.
DEFAULT_ENGINE = os.environ.get("ODIN_DEFAULT_ENGINE", "test_theme")

# The contract every engine must satisfy to be renderable by render.py. A file in
# this folder that lacks any of these is not offered in the dropdown.
_REQUIRED = (
    "new_prs", "export_pdf", "real_img",
    "s_title", "s_toc", "s_objectives", "s_agenda", "s_expectations",
    "s_open_hook", "s_sec_intro", "s_sec_obj_exp", "s_ci", "s_cp",
    "s_clinical_example", "s_key_fact", "s_analogy",
    "s_close_exaggerate", "s_thankyou",
)

_CACHE: dict = {}   # engine_id -> loaded module (loaded once, reused)


def _has_contract(mod) -> bool:
    return all(hasattr(mod, name) for name in _REQUIRED)


def _missing(mod) -> list:
    return [n for n in _REQUIRED if not hasattr(mod, n)]


def _load_file_engine(engine_id: str):
    path = TEMPLATES_DIR / f"{engine_id}.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(f"odin_template_{engine_id}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def default_engine_id() -> str:
    return DEFAULT_ENGINE


def load_engine(engine_id: str | None):
    """Return the engine module for `engine_id` (falls back to the default when
    empty). Raises ValueError for an unknown id or a module missing the contract.
    Loaded modules are cached, so an engine is imported at most once."""
    engine_id = engine_id or DEFAULT_ENGINE
    if engine_id in _CACHE:
        return _CACHE[engine_id]
    mod = _load_file_engine(engine_id)
    if mod is None:
        raise ValueError(f"unknown template engine: {engine_id!r}")
    if not _has_contract(mod):
        raise ValueError(
            f"template '{engine_id}' is missing required builders: "
            f"{', '.join(_missing(mod))}")
    _CACHE[engine_id] = mod
    return mod


def _language_ids() -> set:
    """Engine ids that render as language lessons (CEFR-graded), not medical decks.
    Lets the frontend show the CEFR level ladder instead of the ISCED one."""
    try:
        from lang_lesson import LANGUAGES
        return set(LANGUAGES)
    except Exception:
        return set()


def list_engines() -> list:
    """Every usable engine, for the frontend dropdown — one per valid `<name>.py`
    template in this folder. Broken/incomplete files are skipped so a bad template
    never takes the picker down. Each entry carries a `language` flag so the UI can
    offer CEFR levels (A1–C2) for language themes."""
    out = []
    for path in sorted(TEMPLATES_DIR.glob("*.py")):
        eid = path.stem
        if eid.startswith("_") or eid == "__init__":
            continue
        try:
            mod = load_engine(eid)
        except Exception:
            continue
        out.append({
            "id": eid,
            "label": getattr(mod, "ENGINE_LABEL", eid.replace("_", " ").title()),
            "description": getattr(mod, "ENGINE_DESCRIPTION", ""),
        })
    lang_ids = _language_ids()
    for e in out:
        e["language"] = e["id"] in lang_ids
    return out


def level_slide_estimates() -> dict:
    """Per-level PER-DECK slide estimate {level_id: {"medical": [lo,hi],
    "language": [lo,hi]}}, so the UI's 'Est. slides' KPI reflects the chosen LEVEL
    and THEME instead of a flat guess. Computed by the engine (which owns the level
    tiers) and shipped once with /api/engines, keeping one source of truth."""
    from lang_lesson import CEFR_LEVELS, estimate_language_slides
    from generate import estimate_medical_slides
    levels = [f"isced{n}" for n in range(10)] + [cid for cid, _ in CEFR_LEVELS]
    return {lv: {"medical": list(estimate_medical_slides(lv)),
                 "language": list(estimate_language_slides(lv))}
            for lv in levels}
