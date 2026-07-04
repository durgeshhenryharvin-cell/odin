# Template library

This folder is Odin's **template/engine library**. Each engine here is a different
**visual format** for the slides. The user picks one from the **Template dropdown**
on the frontend, and the whole course is rendered in that engine's look. The deck
*content* (the AI-written JSON) is identical across engines — only the *format*
changes.

## How it works

- `render.py` calls `templates.load_engine(<id>)` and drives the returned module.
- `templates.list_engines()` feeds the frontend dropdown (`GET /api/engines`).
- The built-in **`swissimr`** engine ("SwissIMR Classic") is the original
  `sif_engine` from the SlideFactory checkout — it is *not* stored here, just
  registered. It stays the default.

## Add a new template

A template is a **complete, self-contained engine file** — just like `sif_engine`.
The easiest way to make one:

1. **Copy** the built-in engine (or the `emerald.py` example) to a new file here,
   e.g. `midnight.py`.
2. **Edit** the palette constants near the top (`C_BG`, `C_RED`, `C_DKBL`, …) and
   any `s_*` builder you want to look different. Set a display name:

   ```python
   ENGINE_LABEL       = "Midnight"
   ENGINE_DESCRIPTION = "Dark theme — navy background, cyan accents."
   ```

3. **Save.** It appears in the dropdown automatically — no other wiring. Pick it
   on the frontend and generate.

### ⚠️ Why a full copy, not `from sif_engine import *`

`from sif_engine import *` and then reassigning a colour constant does **not**
restyle the deck. In Python, an inherited function (e.g. `s_title`, `base_slide`)
always reads the globals of the module where it was **defined** — `sif_engine` —
so your new module's `C_RED` is ignored by every builder you didn't redefine.
That's why each engine is a standalone file that owns its own constants **and**
its own builders. The `emerald.py` example is exactly this: a full copy of the
engine with only the palette block changed.

## The contract (what every engine must expose)

An engine module **must** define these (same names/signatures as `sif_engine`),
or it is skipped in the dropdown:

- Setup / output: `new_prs`, `export_pdf`, `real_img`
- Mutable globals used per deck: `IMG_DIR`, `FELLOWSHIP`
- Brand colours referenced by the renderer: `C_DKBL`, `C_RED`, `C_BLUE`,
  `C_TEAL`, `C_ORAN`
- Slide builders: `s_title`, `s_toc`, `s_objectives`, `s_agenda`,
  `s_expectations`, `s_open_hook`, `s_sec_intro`, `s_sec_obj_exp`, `s_ci`,
  `s_cp`, `s_clinical_example`, `s_key_fact`, `s_analogy`,
  `s_close_exaggerate`, `s_thankyou`
- Optional (used only when the deck has them): `s_benefits_split`, `s_defeats`,
  `s_close`

Because a new file usually starts with `from sif_engine import *`, it satisfies
the whole contract for free and you only override what you want to look different.

## Notes

- Files starting with `_` and `__init__.py` are ignored.
- The engine id is the filename stem (`midnight.py` → id `midnight`).
- `ENGINE_LABEL` / `ENGINE_DESCRIPTION` are optional; without a label the id is
  title-cased for display.
- Change the default engine with `ODIN_DEFAULT_ENGINE=<id>`.
