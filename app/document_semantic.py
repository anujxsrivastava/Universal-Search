"""Experimental local document retrieval using the installed CLIP text encoder.

Short, overlapping windows avoid encoding a whole document as a single truncated
prompt. CLIP is not trained as a multilingual document retrieval model. This
feature is deliberately separate from image similarity calibration.
"""
import threading

from . import db, semantic, e5

MAX_CHUNKS = 32
CHUNK_WORDS = 24
STRIDE = 16
MIN_SIMILARITY = 0.70


def chunks(text, long=False):
    words = text.split()
    window, stride = (100, 80) if long else (CHUNK_WORDS, STRIDE)
    return [" ".join(words[i:i + window]) for i in range(0, len(words), stride)][:MAX_CHUNKS]


def ready():
    return e5.ready() or semantic.ready()


def get_embedder():
    return e5.get_embedder() if e5.ready() else semantic.get_embedder()


def embed_pending(stop: threading.Event, embedder=None):
    np = semantic._np()
    encoder = embedder or get_embedder()
    with db.connect() as conn:
        rows = conn.execute("""SELECT f.id,f.mtime_ns,c.text,c.extracted_at FROM files f
            JOIN content c ON c.file_id=f.id LEFT JOIN document_vectors v ON v.file_id=f.id
            AND v.model=? AND v.mtime_ns=f.mtime_ns AND v.content_version=c.extracted_at
            WHERE f.type IN ('document','pdf') AND length(trim(c.text))>0 AND v.file_id IS NULL""",
            (encoder.model_id,))
        for row in rows:
            if stop.is_set():
                return
            try:
                passage = getattr(encoder, "embed_passage", encoder.embed_text)
                mat = np.stack([passage(part) for part in chunks(row["text"], hasattr(encoder, "embed_passage"))]).astype(np.float32)
                blob, dim, error = mat.tobytes(), mat.shape[1], None
            except Exception as exc:
                blob, dim, error = None, 0, str(exc)[:300]
            with conn:
                conn.execute("""INSERT OR REPLACE INTO document_vectors
                    (file_id,model,mtime_ns,content_version,vectors,dim,error)
                    SELECT f.id,?,f.mtime_ns,c.extracted_at,?,?,? FROM files f
                    JOIN content c ON c.file_id=f.id WHERE f.id=? AND f.mtime_ns=?
                    AND c.extracted_at=? AND c.text=?""",
                    (encoder.model_id, blob, dim, error, row["id"], row["mtime_ns"],
                     row["extracted_at"], row["text"]))


def query_hits(conn, query, embedder=None, allowed=None):
    np = semantic._np()
    encoder = embedder or get_embedder()
    q = encoder.embed_text(query)
    hits = []
    for row in conn.execute("""SELECT v.file_id,v.vectors,v.dim FROM document_vectors v
        JOIN files f ON f.id=v.file_id JOIN content c ON c.file_id=f.id
        WHERE v.model=? AND v.mtime_ns=f.mtime_ns AND c.extracted_at=v.content_version
        AND v.vectors IS NOT NULL""", (encoder.model_id,)):
        if (allowed is not None and row["file_id"] not in allowed) or row["dim"] != q.size:
            continue
        score = float((np.frombuffer(row["vectors"], dtype=np.float32).reshape(-1, q.size) @ q).max())
        if score >= (0.78 if hasattr(encoder, "embed_passage") else MIN_SIMILARITY):
            hits.append((row["file_id"], score))
    ranked = sorted(hits, key=lambda h: -h[1])
    if ranked and hasattr(encoder, "embed_passage"):
        ranked = [h for h in ranked if h[1] >= ranked[0][1] - 0.08]
    return ranked[:semantic.TOP_K]
