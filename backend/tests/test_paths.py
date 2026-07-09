"""Pure path/format + deck-quality helper tests."""
import paths


def test_key_is_course_scoped_and_dot_safe():
    assert paths.key("abc", "1.1") == "abc__1_1"
    assert paths.key(None, "2.3") == "none__2_3"
    # two courses sharing a subnum get different keys
    assert paths.key("c1", "1.1") != paths.key("c2", "1.1")


def test_fellowship_label_trims_prefix():
    t = "Swiss IMR by Henry Harvin Fellowship in Laser Dentistry"
    assert paths.fellowship_label(t) == "Fellowship in Laser Dentistry"
    assert paths.fellowship_label("No keyword here") == "No keyword here"


def test_deck_quality_composite():
    deck = {"sections": [{"slides": [
        {"src": "Ref 1", "bullets": ["value is 42 mm"], "pearl": {"body": "p"}, "image": "x.png"},
        {"src": "",      "bullets": ["no numbers here"], "pearl": {}},
    ]}]}
    q = paths.deck_quality(deck)
    assert q["slides"] == 2
    assert q["cite_pct"] == 50      # 1 of 2 slides cited
    assert q["num_pct"] == 50       # 1 of 2 has a number
    assert q["images"] == 1
    assert 0 <= q["quality"] <= 100
