#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, json, time, sqlite3, logging, re
from typing import Any, Dict, List, Optional
from pathlib import Path
from dotenv import load_dotenv

# Load .env and .env.local if present (without overriding already-exported vars)
_here = Path(__file__).resolve().parent
for name in (".env.local", ".env"):
    p = _here / name
    if p.exists():
        load_dotenv(p, override=False)

from flask import Flask, request, jsonify
from flask_cors import CORS


# -------- App & CORS --------
app = Flask(__name__)
CORS(
    app,
    resources={r"/*": {"origins": ["http://localhost:3000", "http://127.0.0.1:3000"]}},
    supports_credentials=True,
    allow_headers=["Content-Type", "Authorization"],
    expose_headers=["Content-Type"],
    methods=["GET", "POST", "DELETE", "OPTIONS"],
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("search_api")

# -------- Environment --------
API_HOST = os.environ.get("API_HOST", "127.0.0.1")
API_PORT = int(os.environ.get("API_PORT", "5000"))

PINECONE_API_KEY = os.environ.get("PINECONE_API_KEY", "")
PINECONE_INDEX = os.environ.get("PINECONE_INDEX", "")

EMBED_PROVIDER = (os.environ.get("EMBED_PROVIDER") or "").strip().lower()  # 'gemini' | 'openai'
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
EMBED_DIM = int(os.environ.get("EMBED_DIM", "768"))  # must match your Pinecone index dim (e.g., 768 for Gemini)

DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(__file__), "app.db"))
FEEDBACK_LOG = os.path.join(os.path.dirname(__file__), "feedback.log.jsonl")

# -------- SQLite bootstrap (saved items + profile cache) --------
def _db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def _init_db():
    conn = _db()
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS saved (
        pmid TEXT PRIMARY KEY,
        ts   INTEGER
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS profile (
        id   INTEGER PRIMARY KEY CHECK (id=1),
        json TEXT
    )
    """)
    conn.commit()
    conn.close()

_init_db()

# -------- Pinecone client (lazy) --------
_pc = None
_pinecone_index = None

def _ensure_pinecone():
    global _pc, _pinecone_index
    if _pinecone_index is not None:
        return _pinecone_index
    if not PINECONE_API_KEY or not PINECONE_INDEX:
        raise RuntimeError("Pinecone not configured. Set PINECONE_API_KEY and PINECONE_INDEX.")

    try:
        from pinecone import Pinecone
    except Exception as e:
        raise RuntimeError("Missing pinecone client. Install with: pip install 'pinecone-client>=5'") from e

    _pc = Pinecone(api_key=PINECONE_API_KEY)
    _pinecone_index = _pc.Index(PINECONE_INDEX)
    return _pinecone_index

# -------- Embeddings --------
def embed_text(text: str) -> List[float]:
    text = (text or "").strip()
    if not text:
        raise RuntimeError("empty query")

    if EMBED_PROVIDER == "gemini":
        if not GEMINI_API_KEY:
            raise RuntimeError("GEMINI_API_KEY not set")
        try:
            import google.generativeai as genai
            genai.configure(api_key=GEMINI_API_KEY)
            # Latest embedding model (768-d)
            model = os.environ.get("GEMINI_EMBED_MODEL", "text-embedding-004")
            resp = genai.embed_content(model=model, content=text)
            vec = resp.get("embedding")
            if not vec or not isinstance(vec, list):
                raise RuntimeError("Gemini returned no embedding")
            if len(vec) != EMBED_DIM:
                raise RuntimeError(f"Embedding dim {len(vec)} != expected {EMBED_DIM}")
            return vec
        except Exception as e:
            raise RuntimeError(f"Gemini embed failed: {e}")

    if EMBED_PROVIDER == "openai":
        if not OPENAI_API_KEY:
            raise RuntimeError("OPENAI_API_KEY not set")
        try:
            from openai import OpenAI
            client = OpenAI(api_key=OPENAI_API_KEY)
            model = os.environ.get("OPENAI_EMBED_MODEL", "text-embedding-3-small")
            out = client.embeddings.create(model=model, input=text)
            vec = out.data[0].embedding
            if len(vec) != EMBED_DIM:
                raise RuntimeError(f"Embedding dim {len(vec)} != expected {EMBED_DIM}")
            return vec
        except Exception as e:
            raise RuntimeError(f"OpenAI embed failed: {e}")

    raise RuntimeError("Set EMBED_PROVIDER to 'gemini' or 'openai'")

# -------- Helpers --------
def _safe_float(x: Any) -> Optional[float]:
    try:
        return float(x)
    except Exception:
        return None

def _now_ts() -> int:
    return int(time.time())

def _append_feedback(entry: dict):
    with open(FEEDBACK_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")

def _pubmed_url(pmid: str) -> str:
    return f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"

def _pluck(meta: Dict[str, Any], key: str, default=None):
    v = meta.get(key, default)
    # normalize lists/strings
    if isinstance(v, list):
        return [str(x) for x in v]
    if v is None:
        return default
    return v

# -------- Routes --------
@app.get("/health")
def health():
    return jsonify({
        "status": "ok",
        "index": PINECONE_INDEX,
        "embed_provider": EMBED_PROVIDER,
        "embed_dim": EMBED_DIM
    })

@app.get("/debug/env")
def debug_env():
    def mask(v):
        if not v: return None
        return v[:4] + "…" + v[-4:]
    return jsonify({
        "EMBED_PROVIDER": os.environ.get("EMBED_PROVIDER"),
        "GEMINI_API_KEY_set": bool(os.environ.get("GEMINI_API_KEY")),
        "GEMINI_API_KEY_preview": mask(os.environ.get("GEMINI_API_KEY") or ""),
        "PINECONE_API_KEY_set": bool(os.environ.get("PINECONE_API_KEY")),
        "PINECONE_INDEX": os.environ.get("PINECONE_INDEX"),
        "EMBED_DIM": os.environ.get("EMBED_DIM"),
    })

@app.route("/search", methods=["GET", "OPTIONS"])
def search():
    if request.method == "OPTIONS":
        return ("", 204)

    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"results": []})

    try:
        k = int(request.args.get("k") or 5)
    except Exception:
        k = 5

    explain = (request.args.get("explain") or "0") == "1"

    # Personalization params (currently unused in this minimal server; pass-through for transparency)
    specialty = (request.args.get("specialty") or "").strip()
    practice  = (request.args.get("practice") or "").strip()
    interests = (request.args.get("interests") or "").strip()
    half_life = int(request.args.get("half_life") or 180)
    ew_raw    = (request.args.get("ew") or "{}").strip()
    try:
        ew = json.loads(ew_raw) if ew_raw else {}
    except Exception:
        ew = {}

    try:
        vec = embed_text(q)
        index = _ensure_pinecone()
        res = index.query(
            vector=vec,
            top_k=k,
            include_metadata=True
        )
        # New SDK returns .matches (list of Match)
        out = []
        for m in getattr(res, "matches", []) or []:
            md = m.metadata or {}
            pmid = str(md.get("pmid") or m.id or "").strip()
            title = md.get("title") or md.get("ArticleTitle") or ""
            journal = md.get("journal") or md.get("Journal") or ""
            pub_date = md.get("pub_date") or md.get("PubDate") or md.get("date") or ""
            article_types = _pluck(md, "ArticleTypes", [])
            mesh_terms = _pluck(md, "MeSH", [])

            item = {
                "pmid": pmid,
                "title": title,
                "journal": journal,
                "pub_date": pub_date,
                "article_types": article_types,
                "mesh_terms": mesh_terms,
                "score": _safe_float(m.score),
            }
            if explain:
                item["explain"] = {
                    "id": m.id,
                    "score": _safe_float(m.score),
                    "namespace": getattr(m, "namespace", None),
                    "metadata_keys": list((md or {}).keys())
                }
            out.append(item)

        return jsonify({"results": out})

    except Exception as e:
        log.exception("search error")
        return jsonify({"error": str(e)}), 500

@app.route("/summarise", methods=["GET", "OPTIONS"])
def summarise():
    if request.method == "OPTIONS":
        return ("", 204)

    pmid = (request.args.get("pmid") or "").strip()
    if not pmid:
        return jsonify({"error": "missing pmid"}), 400

    try:
        # Fetch single vector to get metadata (fast path)
        index = _ensure_pinecone()
        fetched = index.fetch(ids=[pmid])
        # SDK v5 returns .vectors dict[str, Vector]
        vec = (getattr(fetched, "vectors", {}) or {}).get(pmid)
        if not vec:
            return jsonify({"pmid": pmid, "present": False, "html": "<p>No record found.</p>"}), 200
        md = getattr(vec, "metadata", {}) or {}

        # Try to form a reasonable HTML summary from metadata we commonly store
        # Priority: summary_html > html > abstract > key_points > fallback
        html = None
        for key in ("summary_html", "html", "summaryHtml", "content_html", "body_html"):
            if isinstance(md.get(key), str) and md[key].strip():
                html = md[key]
                break

        if not html:
            if isinstance(md.get("abstract"), str) and md["abstract"].strip():
                html = f"<h4>Abstract</h4><p>{_sanitize_text(md['abstract'])}</p>"
            elif isinstance(md.get("KeyPoints"), list) and md["KeyPoints"]:
                lis = "".join(f"<li>{_sanitize_text(x)}</li>" for x in md["KeyPoints"])
                html = f"<h4>Key points</h4><ul>{lis}</ul>"

        if not html:
            title = md.get("title") or md.get("ArticleTitle") or ""
            html = f"<p>{_sanitize_text(title) or 'No summary available.'}</p>"

        return jsonify({"pmid": pmid, "html": html})

    except Exception as e:
        log.exception("summarise error")
        return jsonify({"error": str(e)}), 500

# -------- Saved items --------
@app.route("/saved", methods=["GET"])
def saved_list():
    conn = _db()
    rows = conn.execute("SELECT pmid, ts FROM saved ORDER BY ts DESC").fetchall()
    conn.close()
    return jsonify({"saved": [{"pmid": r["pmid"], "ts": r["ts"]} for r in rows]})

@app.route("/saved", methods=["POST"])
def saved_add():
    data = request.get_json(silent=True) or {}
    pmid = str(data.get("pmid", "")).strip()
    if not pmid:
        return jsonify({"error": "pmid required"}), 400
    try:
        conn = _db()
        conn.execute("INSERT OR REPLACE INTO saved (pmid, ts) VALUES (?, ?)", (pmid, _now_ts()))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "pmid": pmid})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/saved/<pmid>", methods=["DELETE"])
def saved_remove(pmid):
    pmid = str(pmid or "").strip()
    if not pmid:
        return jsonify({"error": "pmid required"}), 400
    try:
        conn = _db()
        conn.execute("DELETE FROM saved WHERE pmid = ?", (pmid,))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "pmid": pmid})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# -------- Feedback --------
@app.post("/feedback")
def feedback():
    try:
        payload = request.get_json(silent=True) or {}
        pmid = str(payload.get("pmid", "")).strip()
        action = str(payload.get("action", "")).strip().lower()  # 'like' | 'dislike'
        if not pmid or action not in ("like", "dislike"):
            return jsonify({"error": "pmid and action ('like'|'dislike') required"}), 400

        entry = {
            "ts": _now_ts(),
            "pmid": pmid,
            "action": action,
            "ua": request.headers.get("User-Agent", ""),
            "ip": request.remote_addr,
        }
        _append_feedback(entry)
        return jsonify({"ok": True, "saved": entry}), 200
    except Exception as e:
        log.exception("feedback error")
        return jsonify({"error": str(e)}), 500

@app.get("/feedback/last")
def feedback_last():
    items = []
    try:
        with open(FEEDBACK_LOG, "r", encoding="utf-8") as f:
            for line in f.readlines()[-50:]:
                items.append(json.loads(line))
    except FileNotFoundError:
        pass
    return jsonify({"count": len(items), "items": items})

# -------- Profile (single-user dev) --------
@app.get("/me")
def me():
    # For dev, we return a single profile stored in SQLite (id=1)
    conn = _db()
    row = conn.execute("SELECT json FROM profile WHERE id=1").fetchone()
    conn.close()
    profile = json.loads(row["json"]) if row and row["json"] else {}
    # Frontend expects { email, profile }
    return jsonify({"email": profile.get("email", "dev@local"), "profile": profile})

@app.post("/me/profile")
def me_profile():
    data = request.get_json(silent=True) or {}
    # minimal validation
    prof = {
        "email": (data.get("email") or "dev@local"),
        "specialty": data.get("specialty"),
        "practice": data.get("practice"),
        "subinterests": data.get("subinterests") or [],
        "recency_half_life_days": int(data.get("recency_half_life_days") or 180),
        "evidence_weights": data.get("evidence_weights") or {},
    }
    conn = _db()
    conn.execute("INSERT OR REPLACE INTO profile (id, json) VALUES (1, ?)", (json.dumps(prof),))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "profile": prof})

# -------- Utils --------
def _sanitize_text(s: Any) -> str:
    if s is None:
        return ""
    text = str(s)
    # minimal cleanup; we do not render raw HTML here
    text = re.sub(r"\s+", " ", text).strip()
    return text

# -------- Main --------
if __name__ == "__main__":
    # Optional: also enable CORS here if importing app elsewhere
    try:
        from flask_cors import CORS as _C
        _C(app, resources={r"/*": {"origins": ["http://localhost:3000", "http://127.0.0.1:3000"]}})
    except Exception:
        pass

    log.info(f"Starting on http://{API_HOST}:{API_PORT}")
    app.run(host=API_HOST, port=API_PORT, debug=True)