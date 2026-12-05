import numpy as np

from faces import core


def _unit(seed: int) -> list[float]:
    v = np.random.default_rng(seed).normal(size=512)
    return (v / np.linalg.norm(v)).tolist()


def _face(emb, px=100, det=0.9):
    return {"bbox": [0, 0, px, px], "det_score": det, "embedding": emb}


def test_pgvector_round_trip():
    v = _unit(1)
    back = core.from_pgvector(core.to_pgvector(v))
    assert back.shape == (512,)
    assert np.allclose(back, v, atol=1e-5)


def test_assign_accepts_clear_top_match():
    got = core.assign({0: [("A1", 0.70), ("A2", 0.30)]}, threshold=0.45, margin=0.08)
    assert got == {0: ("A1", 0.70)}


def test_assign_rejects_below_threshold_and_close_runner_up():
    got = core.assign({0: [("A1", 0.40)], 1: [("A2", 0.60), ("A3", 0.56)]}, threshold=0.45, margin=0.08)
    assert got == {}


def test_assign_one_face_per_researcher_and_no_second_choice():
    # Both faces' top is A1; face 1 is closer. Face 0 must NOT fall back to A2.
    got = core.assign({0: [("A1", 0.60), ("A2", 0.50)], 1: [("A1", 0.80), ("A3", 0.20)]},
                      threshold=0.45, margin=0.08)
    assert got == {1: ("A1", 0.80)}


def test_find_self_drops_only_the_closest_face():
    me = _unit(7)
    faces = [_face(_unit(8)), _face(me), _face(me)]  # a twin: only one face is removed
    assert core.find_self(faces, me) == 1
    assert core.find_self([_face(_unit(9))], me) is None
    assert core.find_self(faces, None) is None


def test_pick_gallery_face_needs_exactly_one_clear_face():
    one = _face(_unit(1))
    tiny = _face(_unit(2), px=30)
    assert core.pick_gallery_face([one, tiny]) is one
    assert core.pick_gallery_face([one, _face(_unit(3))]) is None
    assert core.pick_gallery_face([tiny]) is None
    assert core.pick_gallery_face([_face(None)]) is None


def test_suggest_threshold_sits_between_impostors_and_genuine():
    out = core.suggest_threshold([0.72], list(np.linspace(-0.1, 0.25, 300)))
    assert out["separated"]
    assert out["impostor_max"] < out["suggested_threshold"] < 0.72


def test_image_mime_accepts_only_png_and_jpeg():
    assert core.image_mime(b"\x89PNG\r\n\x1a\n" + b"\0" * 10) == "image/png"
    assert core.image_mime(b"\xff\xd8\xff\xe0" + b"\0" * 10) == "image/jpeg"
    assert core.image_mime(b"\0\0\0\x18ftypheic") is None   # iPhone HEIC
    assert core.image_mime(b"GIF89a") is None
    assert core.image_mime(b"") is None
