"""Acquire a limited, attributed Open Images sample, or evaluate it offline.

Only human-verified labels and metadata marked CC BY 2.0 are accepted.
No images or model weights are committed. Results distinguish unknown labels.
"""
import argparse
import csv
import json
import random
import re
import socket
import time
import urllib.request
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

CLASSES = ("Dog", "Cat", "Car", "Flower", "Bicycle", "Airplane")
ROOT = "https://storage.googleapis.com/openimages/"
METADATA = ROOT + "2018_04/validation/validation-images-with-rotation.csv"
LABELS = ROOT + "v5/validation-annotations-human-imagelabels.csv"
NAMES = ROOT + "v6/oidv6-class-descriptions.csv"
PIXELS = "https://open-images-dataset.s3.amazonaws.com/validation/"


def get(url, path):
    if path.is_file():
        return
    with urllib.request.urlopen(url, timeout=60) as response, path.open("wb") as out:
        while block := response.read(1024 * 1024):
            out.write(block)


def acquire(folder, per_class):
    from PIL import Image
    folder.mkdir(parents=True, exist_ok=True)
    for url, name in [(METADATA, "metadata.csv"), (LABELS, "labels.csv"), (NAMES, "names.csv")]:
        get(url, folder / name)
    with (folder / "names.csv").open(encoding="utf-8", newline="") as f:
        names = dict(csv.reader(f))
    labels = defaultdict(dict)
    with (folder / "labels.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            name = names.get(row["LabelName"])
            if name in CLASSES and row["Confidence"] in ("0", "1"):
                labels[row["ImageID"]][name] = int(row["Confidence"])
    metadata = {}
    with (folder / "metadata.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            iid = row["ImageID"]
            if iid in labels and re.fullmatch("[0-9a-f]{16}", iid) and "creativecommons.org/licenses/by/2.0" in row["License"]:
                metadata[iid] = row
    selected = {}
    rng = random.Random(42)
    for cls in CLASSES:
        ids = sorted(i for i in metadata if labels[i].get(cls) == 1 and i not in selected)
        rng.shuffle(ids)
        count = 0
        for iid in ids:
            path = folder / (iid + ".jpg")
            try:
                get(PIXELS + path.name, path)
                with Image.open(path) as img:
                    img.verify()
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
                continue
            row = metadata[iid]
            selected[iid] = {"file": path.name, "verified_labels": labels[iid],
                             "author": row["Author"], "license": row["License"],
                             "source": row["OriginalLandingURL"], "sample_class": cls}
            count += 1
            if count >= per_class:
                break
            time.sleep(0.15)
        if count != per_class:
            raise RuntimeError(f"Only {count} usable {cls} photos")
    (folder / "manifest.json").write_text(json.dumps(list(selected.values()), ensure_ascii=False, indent=2), encoding="utf-8")


def evaluate(folder, output):
    import numpy as np
    from PIL import Image
    from app import semantic
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    # Downloads must have happened before this stage. Reject Python network use.
    with patch.object(socket.socket, "connect", side_effect=RuntimeError("offline evaluation")), \
         patch.object(socket, "create_connection", side_effect=RuntimeError("offline evaluation")):
        encoder = semantic.ClipEmbedder()
        start = time.perf_counter()
        vectors = []
        for row in manifest:
            with Image.open(folder / row["file"]) as image:
                vectors.append(encoder.embed_image(image.convert("RGB")))
        matrix = np.vstack(vectors)
        results = {}
        for cls in CLASSES:
            scores = matrix @ encoder.embed_text("a photograph of a " + cls.lower())
            order = np.argsort(-scores)
            top = order[:10]
            known = [manifest[i]["verified_labels"].get(cls) for i in top]
            positives = sum(row["verified_labels"].get(cls) == 1 for row in manifest)
            chosen = [int(i) for i in order[:semantic.TOP_K]
                      if scores[i] >= max(semantic.MIN_SIMILARITY, scores[order[0]] - semantic.MARGIN)]
            results[cls] = {"top10_verified_positive": known.count(1), "top10_verified_negative": known.count(0),
                            "top10_unknown": known.count(None), "verified_positives": positives,
                            "retrieved_verified_positives": sum(manifest[i]["verified_labels"].get(cls) == 1 for i in chosen),
                            "retrieved": len(chosen)}
        # Real text-to-text encoder smoke on original paraphrase fixtures.
        # This measures ranking, not a comprehensive document quality benchmark.
        documents = {
            "invoice": "Amount due thirty rupees. Supplier issued a bill for vehicle spare parts.",
            "exam": "Study trigonometry and algebra before the entrance examination.",
            "trip": "Train ticket reservation for the journey to Jaipur.",
            "health": "Appointment scheduled for a routine dental cleaning.",
            "meeting": "Minutes from the team discussion about the software release.",
            "hindi": "गणित परीक्षा की तैयारी और सूत्र अभ्यास",
        }
        queries = {
            "invoice": "supplier payment receipt",
            "exam": "math entrance test preparation",
            "trip": "railway travel booking",
            "health": "dentist appointment",
            "meeting": "work discussion notes",
            "hindi": "गणित परीक्षा",
        }
        doc_ids = list(documents)
        doc_matrix = np.vstack([encoder.embed_text(documents[i]) for i in doc_ids])
        doc_results = {}
        for expected, query in queries.items():
            scores = doc_matrix @ encoder.embed_text(query)
            order = np.argsort(-scores)
            doc_results[expected] = {"query": query, "top": doc_ids[int(order[0])],
                                    "expected_rank": list(order).index(doc_ids.index(expected)) + 1,
                                    "top_score": float(scores[order[0]])}
        report = {"model": encoder.model_id, "photos": len(manifest),
                  "seconds": time.perf_counter() - start, "queries": results,
                  "document_paraphrase_smoke": doc_results}
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["acquire", "evaluate"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--per-class", type=int, default=40)
    parser.add_argument("--output", type=Path, default=Path("photo-results.json"))
    args = parser.parse_args()
    if args.action == "acquire":
        if not 1 <= args.per_class <= 50:
            parser.error("per-class must be 1–50")
        acquire(args.folder, args.per_class)
    else:
        evaluate(args.folder, args.output)
