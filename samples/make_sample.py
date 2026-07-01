"""Emit samples/sample_deck.json — a realistic cardiac deck that exercises every
slide type and a VARIABLE number of content slides per section (4..6). Doubles as
the canonical schema example handed to the content generator.
"""
import json
import os

SECTIONS = [
    ("Cardiac Chambers & Walls", "RA · RV · LA · LV · wall segments", 6),
    ("Cardiac Valves — Anatomy & Function", "aortic · mitral · tricuspid · pulmonary", 5),
    ("The Aortic Root", "annulus · sinuses · STJ · coronary ostia", 4),
    ("Mitral Apparatus & LAA", "leaflets · chordae · papillary muscles · appendage", 5),
    ("Interatrial Septum & Haemodynamics", "fossa ovalis · PFO · pressures for intervention", 4),
]


def content_slide(sec_name, k):
    return {
        "title": f"{sec_name}: Key Concept {k}",
        "bullets": [
            f"Quantitative threshold {k}: normal range stated with units (e.g. 2.5–4.5 cm).",
            "Second measurable point with an established cut-off value.",
            "Mechanistic explanation tied to structural intervention relevance.",
            "Pitfall / common error to avoid during assessment.",
        ],
        "src": "Otto CM et al. ASE Guidelines 2017; ESC/EACTS 2021.",
        "pearl": {
            "head": "Clinical Pearl",
            "body": f"Practical bedside rule for {sec_name.lower()} — concept {k}.",
            "src": "Lang RM et al. ASE 2015.",
        },
        # No "image" key here -> renderer uses the clinical-pearl fallback. A real
        # asset filename (in the engine image bank) would switch this to s_ci.
    }


def section(num, name, topics, n_slides):
    return {
        "num": num,
        "name": name,
        "topics": topics,
        "objectives": [
            f"Describe the normal anatomy relevant to {name.lower()}.",
            f"State the key measurements and thresholds for {name.lower()}.",
            "Relate the structure to a specific structural-intervention decision.",
        ],
        "expectations": [
            "Identify the structures on a labelled image.",
            "Recall at least two numeric thresholds.",
            "Explain one interventional implication.",
        ],
        "slides": [content_slide(name, k + 1) for k in range(n_slides)],
        "clinical_example": {
            "history": f"68-year-old referred for assessment relevant to {name.lower()}.",
            "findings": "Structured measurements within/outside the stated thresholds.",
            "diagnosis": "Diagnosis consistent with the measured findings.",
            "outcome": "Management decision and follow-up plan documented.",
            "source": "Illustrative teaching case.",
        },
        "key_fact": {
            "fact": f"The single most outcome-relevant number in {name.lower()}.",
            "explanation": "Why this threshold changes the interventional plan.",
            "source": "ESC/EACTS 2021 Valvular Heart Disease Guidelines.",
        },
        "analogy": {
            "topic": name,
            "analogy_text": "An everyday comparison that makes the concept intuitive.",
            "medical_text": "The precise medical mapping of that analogy.",
        },
    }


def build():
    return {
        "subnum": "1.1",
        "title": "Cardiac Anatomy & Physiology Relevant to Structural Intervention",
        "subtitle": "Chambers & Walls · Valves · Aortic Root · Mitral Apparatus & LAA · Septum",
        "toc": [[f"Section {i+1}: {name}", topics] for i, (name, topics, _) in enumerate(SECTIONS)],
        "objectives": [
            "Identify the four cardiac chambers and wall segments on imaging.",
            "State normal valve dimensions and the thresholds that trigger intervention.",
            "Describe the aortic root components relevant to TAVI sizing.",
            "Outline the mitral apparatus and LAA anatomy for structural procedures.",
            "Interpret interatrial septal anatomy and pressures for intervention.",
        ],
        "agenda": [f"Section {i+1}: {name}" for i, (name, _, _) in enumerate(SECTIONS)],
        "expectations": {
            "dont": ["Skip the systematic sweep.", "Quote precision beyond the evidence.",
                     "Ignore the clinical question."],
            "do": ["Use established ranges.", "State the interventional relevance.",
                   "Cite the guideline."],
        },
        "open_hook": {
            "bignum": "1 in 8",
            "headline": "adults over 75 has clinically significant valve disease",
            "body_lead": "Accurate structural anatomy is the difference between a ",
            "body_bold": "successful intervention",
            "body_tail": " and a preventable complication.",
            "src": "Nkomo VT et al. Lancet 2006; ESC 2021.",
            "kicker": "THE REALITY",
        },
        "benefits": {
            "personal": ["Read structural studies with confidence.",
                         "Speak the interventional team's language."],
            "professional": ["Contribute to TAVI/TEER planning.",
                             "Reduce reporting errors on structural cases."],
        },
        "sections": [section(i + 1, name, topics, n) for i, (name, topics, n) in enumerate(SECTIONS)],
        # "defeats" intentionally OMITTED -> matches the gold (2.1 / 3.x have no DEFEATS slide).
        # Gold close = "WHY THIS MATTERS" vision statement (s_close_exaggerate).
        "close": {
            "body": "Every structural intervention you will ever assist begins with the "
                    "anatomy on this deck. Master it once, and every case afterwards is safer.",
            "punch": ["Precise anatomy", " is ", "precise intervention."],
            "src": "Course faculty.",
        },
        "thankyou_subtitle": "Cardiac Anatomy & Physiology for Structural Intervention",
    }


if __name__ == "__main__":
    here = os.path.dirname(__file__)
    out = os.path.join(here, "sample_deck.json")
    deck = build()
    open(out, "w").write(json.dumps(deck, indent=2, ensure_ascii=False))
    nslides = (1 + bool(deck["toc"]) + 3 + 1  # title toc obj agenda exp
               + 1 + 1)  # open_hook benefits
    for s in deck["sections"]:
        nslides += 2 + len(s["slides"]) + 3
    nslides += 2  # close + thankyou
    print(f"wrote {out} · ~{nslides} slides · {len(deck['sections'])} sections")
