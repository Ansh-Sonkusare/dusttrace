"""Resident photo labels (issue #74): zero-shot CLIP on CPU. These need the `vision` extra and the model files
(fetched once into DUSTTRACE_MODEL_DIR, about 300 MB); without onnxruntime they skip."""

import io

import numpy as np
import pytest

from dusttrace import photos

ort = pytest.importorskip("onnxruntime")
Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")


@pytest.fixture(scope="session")
def labeller():
    return photos.Labeller()


def jpeg(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def sky():
    t = np.linspace(0, 1, 480)[:, None, None]
    a = np.array([90, 150, 230]) * (1 - t) + np.array([235, 240, 250]) * t
    return Image.fromarray(np.broadcast_to(a, (480, 640, 3)).astype(np.uint8))


def truck():
    im = sky()
    d = ImageDraw.Draw(im)
    d.rectangle([0, 330, 640, 480], fill=(90, 90, 95))                          # road
    d.rectangle([90, 200, 420, 330], fill=(200, 160, 30))                       # tipper body
    d.polygon([(95, 200), (160, 140), (330, 130), (415, 200)], fill=(170, 120, 70))  # its load of sand, open
    d.rectangle([430, 220, 560, 330], fill=(210, 40, 30))                       # cab
    d.rectangle([450, 235, 540, 280], fill=(150, 200, 230))
    for x in (150, 330, 500):
        d.ellipse([x - 38, 300, x + 38, 376], fill=(20, 20, 20))
    return im


def heap():
    rng = np.random.default_rng(1)
    im = sky()
    d = ImageDraw.Draw(im)
    d.rectangle([0, 300, 640, 480], fill=(150, 130, 100))
    grit = rng.integers(60, 160, (480, 640, 1)).repeat(3, 2).astype(np.uint8)
    grit[..., 0] = np.clip(grit[..., 0] + 30, 0, 255)
    mask = Image.new("L", (640, 480), 0)
    ImageDraw.Draw(mask).polygon([(80, 420), (230, 170), (330, 140), (470, 210), (590, 420)], fill=255)
    im.paste(Image.fromarray(grit), (0, 0), mask)
    for _ in range(60):  # broken pieces
        x, y, s = rng.integers(120, 540), rng.integers(220, 410), rng.integers(8, 26)
        d.polygon([(x, y), (x + s, y + rng.integers(-8, 8)), (x + s // 2, y + s)],
                  fill=tuple(int(v) for v in rng.integers(90, 200, 3)))
    return im


def test_the_tokenizer_matches_clip():
    tok = photos.Tokenizer(photos.fetch())
    assert tok("a photo of a cat") == [49406, 320, 1125, 539, 320, 2368, 49407]
    assert tok("A pile of construction debris, left uncovered!") == [
        49406, 320, 13930, 539, 4585, 19208, 267, 1823, 28234, 256, 49407]


def test_every_prompt_is_plain_short_english():
    assert list(photos.PROMPTS) == list(photos.LABELS)
    for label, prompts in photos.PROMPTS.items():
        assert prompts and all(p.isascii() and len(p.split()) < 30 for p in prompts), label


def test_photos_are_resized_and_centre_cropped_like_clip():
    img = Image.new("RGB", (1280, 720), (124, 117, 104))  # CLIP's mean colour, which normalises to zero ...
    ImageDraw.Draw(img).rectangle([0, 0, 200, 720], fill=(255, 0, 0))  # ... with red bands the crop cuts off
    ImageDraw.Draw(img).rectangle([1080, 0, 1280, 720], fill=(255, 0, 0))
    x = photos.pixels(jpeg(img))
    assert x.shape == (1, 3, 224, 224) and x.dtype == np.float32
    assert np.abs(x).max() < 0.1


def test_the_model_names_what_it_sees_and_says_unclear_otherwise(labeller):
    for img, expected in ((truck(), "uncovered_truck"), (heap(), "uncovered_debris"), (sky(), "unclear")):
        label, confidence = labeller(jpeg(img))
        assert label == expected and 0.5 < confidence <= 1


def test_label_photos_labels_new_photos_and_leaves_labelled_ones_alone(conn, labeller):
    ids = [r[0] for r in conn.execute(
        "insert into citizen_reports (site_id, kind) values ('A','uncovered_truck'), ('A','other'), ('B','other'), "
        "('C','other') returning id").fetchall()]
    for rid, img in zip(ids[:2], (truck(), sky())):
        conn.execute("insert into report_photos (report_id, jpeg, width, height) values (%s, %s, 640, 480)", (rid, jpeg(img)))
    conn.execute("""insert into report_photos (report_id, jpeg, width, height, label, label_confidence, label_model)
                    values (%s, %s, 640, 480, 'no_barricade', 0.42, 'an earlier model')""", (ids[2], jpeg(heap())))
    conn.execute("insert into report_photos (report_id, jpeg, width, height) values (%s, %s, 64, 48)", (ids[3], b"\xff\xd8\xff\xd9"))
    conn.commit()

    out = photos.label_photos(conn, labeller)
    assert out == {"labelled": 2, "unreadable": 1, "labels": {"uncovered_truck": 1, "unclear": 1}, "model": photos.MODEL}
    rows = {r[0]: r[1:] for r in conn.execute(
        "select report_id, label, label_confidence, label_model, labelled_at is not null from report_photos").fetchall()}
    for rid in ids[:2]:
        label, conf, model, stamped = rows[rid]
        assert label in photos.LABELS and 0 <= conf <= 1 and model == photos.MODEL and stamped
    assert rows[ids[0]][0] == "uncovered_truck" and rows[ids[1]][0] == "unclear"
    assert rows[ids[2]] == ("no_barricade", pytest.approx(0.42), "an earlier model", False)
    assert rows[ids[3]] == (None, None, photos.MODEL, True)  # not a photo the model can read; left for an officer
    assert photos.label_photos(conn, labeller) == {"labelled": 0, "unreadable": 0, "labels": {}, "model": photos.MODEL}
    assert "clip-vit-base-patch32" in photos.MODEL and photos.REVISION[:7] in photos.MODEL
