"""Odin v2 — deterministic curriculum parser (NO LLM).

The PDF is a Module/Sub-Module table: each 'Module N' heading owns the bulleted
lines beneath it, and every bullet is one sub-module. Pure rules → same input
always yields the same output, instant, zero tokens.
"""
import hashlib
import re

# Bump when the parse logic changes so cached outlines from an older parser are
# re-parsed automatically. v3: deterministic (no-LLM) parser. v4: stop truncating
# a sub-module that ends with its module's name (strip the leaked name as a
# whole-segment header or leading prefix only, never a legitimate suffix).
# v5: every module and sub-module carries a stable `id` (see node_id).
PARSER_VERSION = 5

BULLET = r"[●•▪‣⁃◦∙]"                       # sub-module bullet marks
MODULE_HDR = re.compile(r"\bModule\s+(\d+)\b", re.I)


def clean(s: str) -> str:
    """Collapse pypdf's doubled spaces/newlines and trim marks/punctuation."""
    return re.sub(r"\s+", " ", (s or "").replace("®", " ")).strip(" \t\n\r-–—:•●")


def count_bullets(text: str) -> int:
    return len(re.findall(BULLET, text))


def node_id(prefix: str, *parts, seen: set | None = None) -> str:
    """Stable identity for one module / sub-module, derived from its content.

    Deliberately a content hash rather than a uuid: re-parsing the same PDF must
    produce the SAME ids, or every re-parse would orphan the CRM links hanging off
    them. It also means a node keeps its identity when it moves position, which a
    positional key ('1.15') can never do.

    `seen` disambiguates the rare case of two identically-titled nodes under one
    module — the second gets a -2 suffix rather than colliding."""
    base = hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:10]
    nid = f"{prefix}{base}"
    if seen is not None:
        n = 2
        while nid in seen:
            nid = f"{prefix}{base}-{n}"
            n += 1
        seen.add(nid)
    return nid


def parse_curriculum_text(text: str) -> dict:
    """Parse curriculum text → {course_title, modules:[{no,title,subs:[...]}]}.

    Handles pypdf column-scramble by (a) taking the module name from the first
    non-bullet line in the block wherever it lands, and (b) stripping any leaked
    module name back out of a bullet's text."""
    matches = list(MODULE_HDR.finditer(text))
    modules = []
    seen: set = set()                      # keeps every node id unique within a course
    for i, mo in enumerate(matches):
        no = int(mo.group(1))
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        block = text[mo.end():end]
        # module name = first non-empty, non-bullet line in the block
        name = ""
        for line in block.splitlines():
            t = line.strip()
            if not t or re.match(BULLET, t):
                continue
            name = clean(t)
            if name:
                break
        # sub-modules = every bullet in the block. The module name also appears as
        # the block's pre-bullet header (and column-scramble can leak it onto a
        # bullet), so we strip it — but ONLY as a whole-segment header or a leading
        # prefix. A sub-module that legitimately ENDS with the module name (e.g.
        # "Evolution of Cardiac Anesthesia" under module "Cardiac Anesthesia") is
        # kept intact rather than truncated to "Evolution of".
        subs = []
        low_name = name.lower() if name else ""
        for seg in re.split(BULLET, block):
            title = clean(seg)
            if not title:
                continue
            if low_name:
                low = title.lower()
                if low == low_name:
                    continue                       # pure module-name header/leak → not a sub-module
                if low.startswith(low_name) and len(title) > len(name):
                    title = clean(title[len(name):])   # leaked module name PREFIX only
            if title:
                subs.append({"id": node_id("s", no, title, seen=seen),
                             "crm_submodule_id": None,
                             "title": title, "topics": [], "status": "ready"})
        mtitle = name or f"Module {no}"
        modules.append({"id": node_id("m", no, mtitle, seen=seen),
                        "crm_module_id": None,
                        "no": no, "title": mtitle, "subs": subs})
    # course title = header text before the first 'Module N', minus column labels
    head = text[:matches[0].start()] if matches else text
    head = re.sub(r"sub\s*module\s+name", " ", head, flags=re.I)
    head = re.sub(r"module\s+name", " ", head, flags=re.I)
    head = re.sub(r"module\s+no\.?", " ", head, flags=re.I)
    head = re.sub(r"duration.*?months", " ", head, flags=re.I)
    return {"course_title": clean(head) or "Curriculum", "modules": modules}
