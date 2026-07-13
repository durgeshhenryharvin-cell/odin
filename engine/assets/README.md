# engine/assets/

Repo-tracked assets so decks render identically on any machine after `git pull`.

- `swissimr_logo.png` — brand logo placed top-left on every slide by the
  `test_theme` and `emerald` engines. Committed on purpose; do not remove.
- `images/` — OPTIONAL local image bank. Content images are normally sourced fresh
  from the web per deck (Wikimedia Commons / Openverse), so this folder can stay
  empty. Drop a pre-verified image library here (or point `ODIN_ENGINE_IMG` at one)
  to reuse images instead of re-downloading. A missing/empty folder is harmless —
  slides without a matching image fall back to the clinical-pearl layout.
