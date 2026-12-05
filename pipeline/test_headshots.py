"""Runs headshots.py with the web, the face model and Supabase swapped for fakes. Catches: a logo or icon sent
to the model, og:image losing to a body image, a two-face or tiny-face image stored as a headshot, a second page
read once the first yielded a portrait, a row missing the key the upsert dedupes on, and a missing Modal login
killing the run instead of skipping the step."""
import headshots

PNG, JPG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20, b"\xff\xd8\xff\xe0" + b"\0" * 20
PAGE = """<html><head><meta property="og:image" content="/img/og-smith.jpg"></head><body>
<img src="/static/logo.png" alt="University logo"><img src="icons/mail.svg">
<img src="/people/smith-portrait.png" alt="Prof. Smith"><img src="/photos/team.jpg" alt="lab photo">
<img src="/photos/tiny.jpg" width="40" alt="photo"></body></html>"""
FACE = {"bbox": [0, 0, 120, 120], "det_score": 0.95, "embedding": [1.0] + [0.0] * 511}
TINY = {**FACE, "bbox": [0, 0, 50, 50]}
IMAGES = {"https://u.edu/img/og-smith.jpg": (JPG, [FACE]),
          "https://u.edu/people/smith-portrait.png": (PNG, [FACE, TINY]),   # one clear face plus a background one
          "https://u.edu/photos/team.jpg": (JPG + b"1", [FACE, FACE])}      # two clear faces: whose page is it?
fetched, embedded, stored = [], [], []


def fake_fetch(url):
    fetched.append(url)
    if url == "https://u.edu/smith/":
        return PAGE.encode()
    if url == "https://u.edu/smith/cv.html":
        raise AssertionError("second page read although the first yielded a portrait")
    return IMAGES[url][0]


def fake_embed(data):
    embedded.append(data)
    faces = next(f for d, f in IMAGES.values() if d == data)
    return {"width": 500, "height": 500, "faces": faces}


headshots.fetch, headshots.embed, headshots.store = fake_fetch, fake_embed, lambda rows: stored.extend(rows)

urls = headshots.image_urls(PAGE, "https://u.edu/smith/", "Jane Smith")
assert urls == ["https://u.edu/img/og-smith.jpg", "https://u.edu/people/smith-portrait.png",
                "https://u.edu/photos/team.jpg"], urls

n = headshots.harvest("A1", "Jane Smith", [None, "https://openalex.org/A1", "https://u.edu/smith/", "https://u.edu/smith/cv.html"])
assert n == 2 and [r["image_url"] for r in stored] == urls[:2], stored
assert len(embedded) == 3                       # the logo, the svg and the 40 px image never reached the model
assert all(r["model"] == "buffalo_l" and len(r["image_sha256"]) == 64 and r["page_url"] == "https://u.edu/smith/" for r in stored)
assert stored[0]["face_px"] == 120 and stored[0]["embedding"].startswith("[1.000000,0.000000")

# No Modal login: one hint on stderr, nothing stored, the step is off for the rest of the run.
def dead(data):
    raise RuntimeError("Modal token missing")
headshots.embed, stored[:], fetched[:] = dead, [], []
assert headshots.harvest("A2", "Jane Smith", ["https://u.edu/smith/"]) == 0 and not stored
assert headshots.harvest("A3", "Jane Smith", ["https://u.edu/smith/"]) == 0 and fetched.count("https://u.edu/smith/") == 1
print("ok")
