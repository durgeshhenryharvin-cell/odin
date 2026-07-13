"""Resolve the local Claude CLI binary — robust to VS Code extension updates.

Historically the path was pinned to one exact `anthropic.claude-code-<ver>` folder
via $ODIN_CLI. VS Code auto-updates that extension (bumping the version in the
folder name and deleting the old one), which silently broke the pin — the CLI was
still installed, just at a new path. This resolver removes that foot-gun.

Resolution order:
  1. $ODIN_CLI, if set AND the file exists — an explicit override always wins.
  2. The newest installed VS Code `anthropic.claude-code-*` native binary
     (auto-detected), so a routine extension update never breaks generation.
  3. The legacy odin v0.1 fallback (kept for older hosts; may not exist).

Returns a Path; callers check `.exists()` and surface a clear error if the CLI is
genuinely not installed.
"""
import os
import re
from pathlib import Path

_LEGACY_FALLBACK = (Path(__file__).resolve().parent.parent.parent
                    / "odin version 0.1" / "node_modules" / ".bin" / "claude")

# ~/.vscode/extensions/anthropic.claude-code-<ver>-<plat>/resources/native-binary/claude
_EXT_GLOB = "anthropic.claude-code-*/resources/native-binary/claude"
_EXT_ROOTS = (".vscode", ".vscode-server", ".vscode-insiders", ".vscodium")


def _version_key(p: Path) -> tuple:
    """Sort key from the version in the folder name, e.g. 2.1.207 -> (2, 1, 207)."""
    m = re.search(r"claude-code-(\d+)\.(\d+)\.(\d+)", str(p))
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def _newest_vscode_cli() -> Path | None:
    home = Path.home()
    cands = []
    for sub in _EXT_ROOTS:
        root = home / sub / "extensions"
        if root.is_dir():
            cands.extend(c for c in root.glob(_EXT_GLOB) if c.exists())
    return max(cands, key=_version_key) if cands else None


def resolve_cli() -> Path:
    """Best available Claude CLI path (see module docstring for the order)."""
    env = os.environ.get("ODIN_CLI")
    if env and Path(env).exists():
        return Path(env)
    auto = _newest_vscode_cli()
    if auto is not None:
        return auto
    # Nothing found — return the configured path (for a clear error) or the legacy one.
    return Path(env) if env else _LEGACY_FALLBACK
