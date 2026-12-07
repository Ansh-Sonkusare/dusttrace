"""Resident photo labels (PRD F2, F10; issue #74): zero-shot CLIP, on CPU, with no training data.

There are no labelled Mumbai site photos to train a YOLO or EfficientNet on, so each photo is compared with
written descriptions of the PRD's four problems and of photos that show none of them ("unclear"): OpenAI's
CLIP ViT-B/32 (Hugging Face Xenova/clip-vit-base-patch32, its fp16 ONNX export, which gives the fp32 model's
embeddings) scores the photo against every description; each label's descriptions are averaged, and a softmax
over the five gives the label and its confidence. CLIP cannot see what is missing, so "no green net" or "no
cover" is told apart by contrast: the unclear label also describes fenced sites and covered loads.

The label is the model's guess and is unevaluated until officers mark it right or wrong. Photos and labels
never leave the console. Needs the `vision` extra; the model files (about 300 MB) download once into
DUSTTRACE_MODEL_DIR (default: .cache/clip at the repository root) and are checked against their SHA-256.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
from functools import lru_cache
from pathlib import Path

import httpx
import numpy as np

from .config import REPO_ROOT

log = logging.getLogger("dusttrace")

LABELS = ("uncovered_debris", "no_barricade", "dry_excavation", "uncovered_truck", "unclear")
PROMPTS = {
    "uncovered_debris": [
        "a photo of a pile of construction debris left in the open",
        "a photo of a heap of rubble and broken bricks on the ground",
        "a photo of a mound of loose sand, soil or gravel",
        "a photo of construction waste dumped beside a road",
        "a photo of demolition rubble lying uncovered"],
    "no_barricade": [
        "a photo of a construction site seen from the street with no fence or hoarding",
        "a photo of a building under construction with no green net on its scaffolding",
        "a photo of the open edge of a building site along a road",
        "a photo of a construction site with nothing between it and the road"],
    "dry_excavation": [
        "a photo of an excavator digging dry soil",
        "a photo of a digger breaking ground at a construction site",
        "a photo of a dusty excavation pit",
        "a photo of a machine scooping up dirt"],
    "uncovered_truck": [
        "a photo of a dump truck carrying sand with no cover",
        "a photo of a truck loaded with soil and debris, open to the air",
        "a photo of a tipper truck full of gravel",
        "a photo of a lorry with an open load of earth"],
    "unclear": [
        "a photo of a city street",
        "a photo of a finished building",
        "a photo of trees, plants or flowers",
        "a photo of a room indoors",
        "a photo of a person",
        "a photo of a painting or a drawing",
        "a blurry or dark photo",
        "a photo of the sky",
        "a photo of a truck with its load covered by a tarpaulin",
        "a photo of a construction site behind a tall fence and green net"],
}

REPO = "Xenova/clip-vit-base-patch32"
REVISION = "6b7c523703ae26e39be4b03774966f8571c7f523"
FILES = {  # path in the repo -> SHA-256
    "onnx/vision_model_fp16.onnx": "35c4e0fb0aeee527dcde1693520b214a34424a786babd530f35366bad5844efd",
    "onnx/text_model_fp16.onnx": "df587ffbf248bf20d44fa6e16adc5ebc27ead691860e5333dbdaab5fd6bf3f6e",
    "vocab.json": "5047b556ce86ccaf6aa22b3ffccfc52d391ea4accdab9c2f2407da5b742d4363",
    "merges.txt": "9fd691f7c8039210e0fced15865466c65820d09b63988b0174bfe25de299051a",
}
_PROMPTS_ID = hashlib.sha256(json.dumps(PROMPTS, sort_keys=True).encode()).hexdigest()[:8]
# What `label_model` stores: the weights and the prompts, since changing either is a different classifier.
MODEL = f"{REPO.split('/')[1]}@{REVISION[:7]} fp16, zero-shot prompts {_PROMPTS_ID}"
LOGIT_SCALE = 100.0  # CLIP's learned temperature, exp(4.6052)
SIZE = 224
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)


def model_dir() -> Path:
    return Path(os.environ.get("DUSTTRACE_MODEL_DIR") or REPO_ROOT / ".cache" / "clip")


def fetch(d: Path | None = None) -> Path:
    """The model files, downloaded once at the pinned revision and checked; later calls only look. Each
    revision has its own folder, so a newer pin never runs on older cached files."""
    d = (d or model_dir()) / REVISION
    for name, sha in FILES.items():
        path = d / name
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        part, h = path.with_suffix(path.suffix + ".part"), hashlib.sha256()
        log.info("downloading %s (%s)", name, REPO)
        with httpx.stream("GET", f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}",
                          follow_redirects=True, timeout=120) as r, open(part, "wb") as f:
            r.raise_for_status()
            for chunk in r.iter_bytes(1 << 20):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != sha:
            part.unlink()
            raise RuntimeError(f"{name}: SHA-256 {h.hexdigest()} is not the pinned {sha}")
        part.rename(path)
    return d


class Tokenizer:
    """CLIP's byte-pair tokenizer for plain ASCII text: lower-cased words, each split by the learned merges."""
    WORD = re.compile(r"'s|'t|'re|'ve|'m|'ll|'d|[a-z]+|[0-9]|[^\sa-z0-9]+")

    def __init__(self, d: Path):
        self.vocab = json.loads((d / "vocab.json").read_text(encoding="utf-8"))
        merges = (d / "merges.txt").read_text(encoding="utf-8").split("\n")[1:]
        self.rank = {tuple(m.split()): i for i, m in enumerate(merges) if m}
        self.bpe = lru_cache(maxsize=None)(self._bpe)

    def _bpe(self, word: str) -> tuple[str, ...]:
        parts = [*word[:-1], word[-1] + "</w>"]
        while len(parts) > 1:
            rank, i = min((self.rank.get(p, float("inf")), i) for i, p in enumerate(zip(parts, parts[1:])))
            if rank == float("inf"):
                break
            pair, out, j = parts[i] + parts[i + 1], [], 0
            while j < len(parts):
                if j < len(parts) - 1 and (parts[j], parts[j + 1]) == (parts[i], parts[i + 1]):
                    out.append(pair)
                    j += 2
                else:
                    out.append(parts[j])
                    j += 1
            parts = out
        return tuple(parts)

    def __call__(self, text: str) -> list[int]:
        if not text.isascii():
            raise ValueError(f"prompts must be plain ASCII: {text!r}")
        words = self.WORD.findall(" ".join(text.split()).lower())
        return [self.vocab["<|startoftext|>"], *(self.vocab[p] for w in words for p in self.bpe(w)),
                self.vocab["<|endoftext|>"]]


def pixels(jpeg: bytes) -> np.ndarray:
    """CLIP's preprocessing: shortest side to 224 px (bicubic), centre crop, scale to 0-1, normalise."""
    from PIL import Image

    img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    w, h = img.size
    short, long = sorted((w, h))
    long = int(SIZE * long / short)
    img = img.resize((SIZE, long) if w < h else (long, SIZE), Image.BICUBIC)
    left, top = (img.width - SIZE) // 2, (img.height - SIZE) // 2
    a = np.asarray(img.crop((left, top, left + SIZE, top + SIZE)), dtype=np.float32) / 255.0
    return ((a - MEAN) / STD).transpose(2, 0, 1)[None]


def _unit(x: np.ndarray) -> np.ndarray:
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


class Labeller:
    """Loads the model once; `labeller(jpeg)` gives (label, confidence in 0-1)."""

    def __init__(self, d: Path | None = None):
        import onnxruntime as ort

        d = fetch(d)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        session = lambda name: ort.InferenceSession(str(d / "onnx" / name), opts, providers=["CPUExecutionProvider"])
        text, tok = session("text_model_fp16.onnx"), Tokenizer(d)
        embed = lambda p: text.run(None, {"input_ids": np.array([tok(p)], dtype=np.int64)})[0][0]
        self.classes = np.stack([_unit(_unit(np.stack([embed(p) for p in PROMPTS[lab]])).mean(0)) for lab in LABELS])
        self.vision = session("vision_model_fp16.onnx")

    def __call__(self, jpeg: bytes) -> tuple[str, float]:
        image = _unit(self.vision.run(None, {"pixel_values": pixels(jpeg)})[0][0])
        logits = LOGIT_SCALE * self.classes @ image
        p = np.exp(logits - logits.max())
        p /= p.sum()
        return LABELS[int(p.argmax())], float(p.max())


def label_photos(conn, labeller: Labeller | None = None) -> dict:
    """Label every resident photo that has no label yet, in every ward; labelled ones are never touched. The
    model loads only when there is something to label. A photo the model can't read stays unlabelled, marked as
    tried by this model so later runs don't load the model again for it."""
    ids = [r[0] for r in conn.execute(
        "select report_id from report_photos where label is null and labelled_at is null order by report_id")]
    out = {"labelled": 0, "unreadable": 0, "labels": {}, "model": MODEL}
    if not ids:
        return out
    labeller = labeller or Labeller()
    for rid in ids:
        (jpeg,) = conn.execute("select jpeg from report_photos where report_id=%s", (rid,)).fetchone()
        try:
            label, confidence = labeller(bytes(jpeg))
        except OSError as e:  # PIL: not an image it can decode
            log.warning("photo for report %s could not be read: %s", rid, e)
            out["unreadable"] += 1
            conn.execute("update report_photos set label_model=%s, labelled_at=now() where report_id=%s and label is null",
                         (MODEL, rid))
            conn.commit()
            continue
        conn.execute("""update report_photos set label=%s, label_confidence=%s, label_model=%s, labelled_at=now()
                         where report_id=%s and label is null""", (label, round(confidence, 4), MODEL, rid))
        conn.commit()
        out["labelled"] += 1
        out["labels"][label] = out["labels"].get(label, 0) + 1
    return out
