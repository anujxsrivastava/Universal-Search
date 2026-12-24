"""Optional multilingual retrieval encoder. Model downloaded explicitly, inference local."""
import hashlib
import os
import threading

from . import db, semantic

REVISION = "761b726"
MODEL_ID = "multilingual-e5-small-int8-" + REVISION
BASE = f"https://huggingface.co/Xenova/multilingual-e5-small/resolve/{REVISION}/"
MODEL_SHA256 = "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193"
FILES = (("model_quantized.onnx", "onnx/model_quantized.onnx", 110_000_000),
         ("tokenizer.json", "tokenizer.json", 1_000_000))
_lock = threading.Lock()
_cached = None
_download_thread = None
_download_error = None


def directory():
    return db.db_path().parent / "models" / MODEL_ID


def installed():
    return all((directory() / name).is_file() and (directory() / name).stat().st_size >= minimum
               for name, _, minimum in FILES)


def ready():
    return installed() and not semantic.missing_packages()


def verify_model(path):
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != MODEL_SHA256:
            raise ValueError("E5 model checksum mismatch; delete the invalid model and retry downloading")


def download():
    for name, remote, size in FILES:
        path = directory() / name
        if not path.is_file() or path.stat().st_size < size:
            semantic._fetch(BASE + remote, path, size)
    try:
        verify_model(directory() / FILES[0][0])
    except ValueError:
        (directory() / FILES[0][0]).unlink(missing_ok=True)
        raise


def start_download():
    global _download_thread, _download_error
    with _lock:
        if _download_thread and _download_thread.is_alive():
            return False
        _download_error = None

        def run():
            global _download_error
            try:
                download()
            except Exception as exc:
                _download_error = str(exc)[:500]
        _download_thread = threading.Thread(target=run, daemon=True, name="e5-download")
        _download_thread.start()
        return True


def status():
    return {"installed": installed(), "ready": ready(),
            "downloading": bool(_download_thread and _download_thread.is_alive()), "error": _download_error}


class E5Embedder:
    model_id = MODEL_ID

    def __init__(self):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        verify_model(directory() / FILES[0][0])
        self.tokenizer = Tokenizer.from_file(str(directory() / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(os.environ.get("CLIP_THREADS", "2")))
        self.session = ort.InferenceSession(str(directory() / FILES[0][0]), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        self.lock = threading.Lock()

    def _embed(self, text, prefix):
        np = semantic._np()
        with self.lock:
            encoded = self.tokenizer.encode(prefix + text)
            inputs = {
                "input_ids": np.array([encoded.ids], dtype=np.int64),
                "attention_mask": np.array([encoded.attention_mask], dtype=np.int64),
                "token_type_ids": np.array([encoded.type_ids], dtype=np.int64),
            }
            feed = {entry.name: inputs[entry.name] for entry in self.session.get_inputs()}
            output = self.session.run(None, feed)[0]
            mask = inputs["attention_mask"][..., None]
            pooled = (output * mask).sum(axis=1) / mask.sum(axis=1).clip(min=1)
            return semantic._normalise(pooled[0])

    def embed_text(self, text):
        return self._embed(text, "query: ")

    def embed_passage(self, text):
        return self._embed(text, "passage: ")


def get_embedder():
    global _cached
    path = directory()
    with _lock:
        if _cached is None or _cached[0] != path:
            _cached = (path, E5Embedder())
        return _cached[1]


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["download"])
    parser.parse_args()
    download()
    print("Verified multilingual E5 model installed.")
