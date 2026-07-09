"""Make the v2 engine package importable.

The engine (generate, render, images, schema, templates, metrics) lives in a
sibling `engine/` directory, not on the normal import path. Any module that
imports an engine module must `import enginepath` FIRST so sys.path is set up.
"""
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))
