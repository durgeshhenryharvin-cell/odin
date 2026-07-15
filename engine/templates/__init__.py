"""Odin v2 — template/engine library (pluggable slide formats).

Each "engine" is a Python module that exposes the SwissIMR `sif_engine` API — the
same slide builders (`new_prs`, `export_pdf`, the `s_*` functions), the `C_*`
brand colours, and the mutable `IMG_DIR` / `FELLOWSHIP` globals. Odin's render.py
drives WHICHEVER engine the user picks from the frontend dropdown, so the SAME
generated deck content can be rendered in any registered format.

To add a new template: drop a `<name>.py` file in THIS folder that mirrors the
`sif_engine` API and (optionally) sets two module-level strings:

    ENGINE_LABEL       = "Human name shown in the dropdown"
    ENGINE_DESCRIPTION = "One-line description of the look"

It then appears in the dropdown automatically — no wiring. A file that fails to
import or is missing a required builder is silently skipped (never breaks the
dropdown). See README.md for the full contract.
"""
import importlib
import importlib.util
import os
import sys
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent

# The original SwissIMR format engine lives in the SlideFactory checkout and is
# shared with 167 gold module scripts, so we do NOT move it — it's registered as
# the built-in "swissimr" engine and loaded from there. New templates dropped in
# this folder may reuse it (`from sif_engine import *`), so its dir is on the path.
_SIF_DIR = os.environ.get("ODIN_ENGINE_DIR", str(TEMPLATES_DIR.parent / "scripts"))
# Only add it if it actually exists. The external swissimr engine is OPTIONAL — the
# in-repo test_theme/emerald engines don't need it — so a missing dir must not
# pollute sys.path or cause import noise on a fresh machine.
if os.path.isdir(_SIF_DIR) and _SIF_DIR not in sys.path:
    sys.path.insert(0, _SIF_DIR)

# The engine selected when a deck/request names none. Defaults to the in-repo
# `test_theme` (a self-contained SwissIMR-look clone) rather than the built-in
# `swissimr`, which needs an EXTERNAL engine file not shipped in the repo — so a
# fresh checkout renders out of the box. Override with ODIN_DEFAULT_ENGINE.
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

# Built-in engines that don't live as a file in this folder.
_BUILTIN = {
    "swissimr": {
        "label": "SwissIMR Classic",
        "description": "The gold Module 2.1 house style — red/navy, Arial, SwissIMR logo.",
    },
}

_CACHE: dict = {}   # engine_id -> loaded module (loaded once, reused)


def _has_contract(mod) -> bool:
    return all(hasattr(mod, name) for name in _REQUIRED)


def _missing(mod) -> list:
    return [n for n in _REQUIRED if not hasattr(mod, n)]


def _load_swissimr():
    return importlib.import_module("sif_engine")   # _SIF_DIR already on sys.path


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
    mod = _load_swissimr() if engine_id == "swissimr" else _load_file_engine(engine_id)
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
    """Every usable engine, for the frontend dropdown. Built-ins first, then any
    valid `<name>.py` template in this folder. Broken/incomplete files are
    skipped so a bad template never takes the picker down. Each entry carries a
    `language` flag so the UI can offer CEFR levels (A1–C2) for language themes."""
    out, seen = [], set()
    for eid, meta in _BUILTIN.items():
        try:
            load_engine(eid)
        except Exception:
            continue
        out.append({"id": eid, "label": meta["label"],
                    "description": meta["description"], "builtin": True})
        seen.add(eid)
    for path in sorted(TEMPLATES_DIR.glob("*.py")):
        eid = path.stem
        if eid.startswith("_") or eid == "__init__" or eid in seen:
            continue
        try:
            mod = load_engine(eid)
        except Exception:
            continue
        out.append({
            "id": eid,
            "label": getattr(mod, "ENGINE_LABEL", eid.replace("_", " ").title()),
            "description": getattr(mod, "ENGINE_DESCRIPTION", ""),
            "builtin": False,
        })
        seen.add(eid)
    lang_ids = _language_ids()
    for e in out:
        e["language"] = e["id"] in lang_ids
    return out
