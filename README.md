# Odin v2 — curriculum → gold-format teaching decks

Upload a curriculum PDF; Odin extracts its Module/Sub-Module structure, writes
structured slide **content** with Claude (parallel, gold Module-3 pedagogy), runs
deterministic quality gates, and renders locked gold-format **PPTX + PDF**. Includes
accounts with role-based permissions, an admin dashboard, and a MongoDB mirror.

## Prerequisites (system packages)

These are OS-level and are **not** installed by `pip` — install them once per machine:

| Tool | Needed for | Install (Debian/Ubuntu) |
|------|------------|-------------------------|
| **Python 3.10+** | everything | `sudo apt install python3 python3-venv` |
| **LibreOffice** | PPTX → PDF conversion (required to render) | `sudo apt install libreoffice` |
| **poppler-utils** | PDF page counts (optional) | `sudo apt install poppler-utils` |
| **MongoDB** | accounts/roles (optional — generation works without it) | see mongodb.com, or run a container |
| **`claude` CLI** | deck generation (your subscription) | the VS Code Claude extension ships one; auto-detected |

After boot, hit **`GET /api/preflight`** (or read the startup log) — it reports exactly
which of the above are present on this machine, so nothing fails silently mid-render.

## Quick start

```bash
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

cp ../.env.example ../.env      # safe defaults — runs as-is; edit only if needed
./run.sh                        # or: uvicorn main:app --reload --port 1201
```

Open **http://127.0.0.1:1201**. The first account you create becomes the **admin**.

### Porting to another machine
`git clone`/`git pull` gives you a working app — the render engines (`test_theme`,
`emerald`), the brand logo (`engine/assets/`), and all config defaults travel with
the repo. To reproduce this machine's setup:

1. Install the **system packages** above.
2. `pip install -r backend/requirements.txt` in a fresh venv.
3. `cp .env.example .env` (defaults are fine; `ODIN_DEFAULT_ENGINE=test_theme`).
4. Have the **`claude` CLI** installed + logged in, and **MongoDB** running for accounts.
5. `GET /api/preflight` to confirm everything is green, then generate.

Content **images** are sourced fresh from the web per deck, so they are not shipped;
that machine just needs internet access. (Set `ODIN_ENGINE_IMG` to reuse a local
image library instead.)

### Things that are easy to miss
1. **The `claude` CLI is auto-detected** (`engine/cli_path.py` finds the newest
   installed VS Code `claude` binary and survives extension updates). Only set
   `ODIN_CLI` in `.env` if auto-detect fails or you want a specific binary. On Linux
   it must be a **Linux** binary, not a Windows `.exe`.
2. **MongoDB must be running for accounts.** Login/roles/permissions live in Mongo
   (`mongodb://127.0.0.1:27017`, db `odin`). Deck generation itself still works
   without Mongo — the mirror just no-ops.
3. **Use the `test_theme` or `emerald` engine** (the default is `test_theme`). The
   original `swissimr` engine depends on an external file that is *not* in the repo;
   `test_theme` is a self-contained clone of the same SwissIMR look.

## Project layout (backend/)

```
main.py                 composition root — creates the app, includes routers, mounts UI
config.py               central settings (reads ../.env then the environment)
logs.py                 logging setup
enginepath.py           puts the sibling engine/ package on sys.path
paths.py                generated/ layout + pure path/format helpers
models.py               pydantic request models
repositories.py         curriculum + completed-deck data access (files + Mongo)
db.py                   MongoDB connection + mirror (no-op if unavailable)
auth.py                 accounts, roles, per-user permissions, sessions
services/
  parsing.py            deterministic (no-LLM) curriculum parser
  generation.py         generate→validate→images→render pipeline + background batch
routers/
  health, curriculum, generation, decks, assets, metrics_routes
static/
  index.html            Deck Studio (user dashboard)
  admin.html            admin dashboard      login.html   sign in / sign up
  dashboard.html        monitoring
  css/tokens.css        shared design tokens (light + dark)
  js/theme.js           shared theme toggle
tests/                  pytest: auth, parsing, paths, schema
```

The engine (`../engine/`: generate, render, images, schema, templates, metrics) is a
separate component and is unchanged by this backend.

## Configuration

All settings have safe defaults; see [`.env.example`](.env.example). Key ones:

| Variable | Default | Purpose |
|----------|---------|---------|
| `ODIN_PORT` | `1201` | server port |
| `ODIN_CLI` | — | path to the Linux `claude` binary (required for generation) |
| `ODIN_MAX_CONCURRENT_DECKS` | `1` | Claude throttles concurrent CLI calls; keep 1 |
| `MONGODB_URI` / `MONGODB_DB` | `mongodb://127.0.0.1:27017` / `odin` | accounts + data mirror |
| `ODIN_MONGO` | `1` | set `0` to disable the Mongo mirror |
| `ODIN_SESSION_DAYS` | `7` | login session lifetime |
| `ODIN_LOG_LEVEL` | `INFO` | logging verbosity |

## Accounts & permissions

- **Roles:** `admin` (all powers + user management) and `user`.
- **Permissions:** `upload`, `generate`, `download` — enforced server-side on
  `/api/parse`, generation/render, and `/api/download`.
- New users default to **download-only**; an admin grants the rest at **/admin**.

## Tests

```bash
cd backend && python -m pytest -q
```
