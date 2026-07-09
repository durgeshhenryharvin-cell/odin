# Odin v2 — curriculum → gold-format teaching decks

Upload a curriculum PDF; Odin extracts its Module/Sub-Module structure, writes
structured slide **content** with Claude (parallel, gold Module-3 pedagogy), runs
deterministic quality gates, and renders locked gold-format **PPTX + PDF**. Includes
accounts with role-based permissions, an admin dashboard, and a MongoDB mirror.

## Quick start

```bash
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

cp ../.env.example ../.env      # then edit ../.env — set ODIN_CLI (see below)
./run.sh                        # or: uvicorn main:app --reload --port 1201
```

Open **http://127.0.0.1:1201**. The first account you create becomes the **admin**.

### Two things that are easy to miss
1. **`ODIN_CLI` must point at a Linux `claude` binary.** Deck generation shells out
   to your local `claude` CLI. The value baked into the engine defaults to a Windows
   `.exe` under `odin version 0.1`, which does **not** run on Linux. Set `ODIN_CLI`
   in `.env` to a real Linux binary (e.g. the VS Code extension's
   `.../resources/native-binary/claude`).
2. **MongoDB must be running for accounts.** Login/roles/permissions live in Mongo
   (`mongodb://127.0.0.1:27017`, db `odin`). Deck generation itself still works
   without Mongo — the mirror just no-ops.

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
