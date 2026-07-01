"""Driver: build 2 sub-module decks from the Pediatric Neuro-Rehab curriculum
through the v2 engine (generate → validate → render), sequentially."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import generate as gen
import render as rnd
import images as imgbank

ROOT = Path(__file__).resolve().parent.parent
DECKS = ROOT / "generated" / "decks"

JOBS = [
    ("1.1", "Introduction to Pediatric Neuro-Rehabilitation",
     ["scope & principles of pediatric neuro-rehabilitation", "the rehabilitation team",
      "ICF framework in children", "goals & family-centred care", "outcome domains"]),
    ("1.2", "Neurodevelopment and Neuroplasticity",
     ["typical motor & cognitive milestones", "mechanisms of neuroplasticity",
      "critical & sensitive periods", "experience-dependent plasticity",
      "implications for rehabilitation timing"]),
]

for subnum, title, topics in JOBS:
    t0 = time.time()
    print(f"\n=== {subnum} {title} ===", flush=True)
    deck = gen.generate_deck(subnum, title, topics,
                             progress=lambda m: print(f"  · {m}", flush=True))
    (ROOT / "generated" / f"deck_{subnum.replace('.', '_')}.json").write_text(
        json.dumps(deck, indent=2, ensure_ascii=False))
    imgbank.attach_images(deck)
    pptx, pdf, pages = rnd.render_deck(deck, str(DECKS))
    val = deck.get("_validation", {})
    print(json.dumps({"subnum": subnum, "pdf": Path(pdf).name, "pages": pages,
                      "valid": val.get("ok"), "secs": round(time.time() - t0, 1)}, indent=2),
          flush=True)

print("\nALL DONE", flush=True)
