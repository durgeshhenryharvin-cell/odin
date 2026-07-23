"""One-shot migration: give existing courses stable node ids + CRM mapping fields.

Courses parsed before PARSER_VERSION 5 have no `id` on their modules / sub-modules,
so there is nothing for a CRM id to hang off. This walks every stored curriculum and
adds them, using the SAME content-hash function the parser now uses — so a later
re-parse of the same PDF produces identical ids and the links survive.

Also stamps `crm_submodule_id` onto completed deck records for any course that is
already linked.

Idempotent: re-running changes nothing. Reads/writes only generated/ — never the CRM.

    python3 migrate_crm_ids.py [--apply]     (default is a dry run)
"""
import enginepath  # noqa: F401
import json
import sys

import paths
import repositories
from services.parsing import node_id


def _upgrade(rec: dict) -> tuple[dict, int, int]:
    """Add id / crm_* fields to a curriculum record. Returns (rec, mods, subs) counts
    of nodes that gained an id."""
    seen: set = set()
    m_added = s_added = 0
    for m in rec.get("modules") or []:
        title = m.get("title") or f"Module {m.get('no')}"
        if not m.get("id"):
            m["id"] = node_id("m", m.get("no"), title, seen=seen)
            m_added += 1
        else:
            seen.add(m["id"])
        m.setdefault("crm_module_id", None)
        for s in m.get("subs") or []:
            if not s.get("id"):
                s["id"] = node_id("s", m.get("no"), s.get("title", ""), seen=seen)
                s_added += 1
            else:
                seen.add(s["id"])
            s.setdefault("crm_submodule_id", None)
    rec.setdefault("crm_course_id", None)
    rec.setdefault("crm_linked_at", None)
    return rec, m_added, s_added


def main(apply: bool):
    print(f"{'APPLYING' if apply else 'DRY RUN — pass --apply to write'}\n")
    tot_m = tot_s = tot_d = 0

    for f in sorted(paths.HISTORY_DIR.glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  !! {f.name}: unreadable ({e})")
            continue
        cid = rec.get("course_id") or f.stem
        rec, m_add, s_add = _upgrade(rec)
        mods = rec.get("modules") or []
        subs = sum(len(m.get("subs") or []) for m in mods)
        print(f"  {cid}  {(rec.get('course_title') or '')[:52]:<52} "
              f"{len(mods):>3} mod {subs:>4} sub  →  +{m_add} +{s_add} ids")
        if apply:
            f.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        tot_m += m_add
        tot_s += s_add

    # Stamp deck records for courses that already carry a CRM link.
    for f in sorted(paths.DECKIDX_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("crm_submodule_id") is not None:
            continue
        sid = repositories.crm_submodule_id(d.get("course_id"), d.get("subnum"))
        if sid is None:
            continue
        d["crm_submodule_id"] = sid
        tot_d += 1
        if apply:
            f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")

    print(f"\n  modules given ids     : {tot_m}")
    print(f"  sub-modules given ids : {tot_s}")
    print(f"  deck records stamped  : {tot_d}")
    if not apply:
        print("\n  Nothing written. Re-run with --apply.")


if __name__ == "__main__":
    main("--apply" in sys.argv)
