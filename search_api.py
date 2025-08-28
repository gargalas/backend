# search_api.py
import os
import json
import math
import re
import sqlite3
import traceback
import secrets, hmac, hashlib, base64, time
from datetime import datetime, UTC
from typing import Any, Dict, Optional, Tuple, List
from pathlib import Path

# --- Optional topic normalization (maps UI labels -> canonical slugs) ---
try:
    from concepts_normalize import normalize_topics  # (labels: List[str]) -> (slugs, unknown)
except Exception:
    def normalize_topics(labels: List[str]):
        # graceful fallback: just slugify labels
        def slug(s: str): return re.sub(r"[^a-z0-9\-]+", "-", s.strip().lower()).strip("-")
        slugs = [slug(x) for x in labels if x and x.strip()]
        return slugs, []

# -------- Env loading (robust) --------
APP_DIR = Path(__file__).resolve().parent

from dotenv import load_dotenv, find_dotenv
loaded_paths = []
p_local = find_dotenv(filename=".env.local", usecwd=True)
if p_local:
    load_dotenv(p_local, override=False); loaded_paths.append(p_local)
p_env = find_dotenv(filename=".env", usecwd=True)
if p_env and p_env not in loaded_paths:
    load_dotenv(p_env, override=False); loaded_paths.append(p_env)
_here = Path(__file__).resolve().parent
for name in (".env.local", ".env"):
    p = _here / name
    if p.exists() and str(p) not in loaded_paths:
        load_dotenv(p, override=False); loaded_paths.append(str(p))

# --- DB paths (now split) ---
ARTICLES_DB_PATH = str(APP_DIR / os.getenv("ARTICLES_DB", "articles.db"))
USERS_DB_PATH    = str(APP_DIR / os.getenv("USERS_DB",    "users.db"))

from flask import Flask, request, jsonify
from flask_cors import CORS
from pinecone import Pinecone
from pinecone.exceptions import UnauthorizedException

print("AUTH_SECRET =", os.environ.get("AUTH_SECRET"))

# ---- ENV ----
GEMINI_API_KEY   = os.getenv("GEMINI_API_KEY")
OPENAI_API_KEY   = os.getenv("OPENAI_API_KEY")
PINECONE_API_KEY = os.getenv("PINECONE_API_KEY")
PINECONE_INDEX   = os.getenv("PINECONE_INDEX", "radiology-articles-768")
AUTH_SECRET      = os.getenv("AUTH_SECRET", "dev-secret-change-me")

# ---- MODELS ----
EMBED_MODEL = "text-embedding-004"  # query embedding model
EMBED_DIM   = int(os.getenv("EMBED_DIM", "768"))
GEMINI_SUMMARY_MODEL = os.getenv("GEMINI_SUMMARY_MODEL", 'gemini-2.5-flash-lite')
OPENAI_SUMMARY_MODEL = os.getenv("OPENAI_SUMMARY_MODEL", "gpt-4o-mini")

# ---- Optional model clients (lazy) ----
USE_GEMINI = bool(GEMINI_API_KEY)
if USE_GEMINI:
    import google.generativeai as genai
    genai.configure(api_key=GEMINI_API_KEY)
    gmodel = genai.GenerativeModel(GEMINI_SUMMARY_MODEL)

USE_OPENAI = bool(OPENAI_API_KEY)
if USE_OPENAI:
    from openai import OpenAI
    oai = OpenAI(api_key=OPENAI_API_KEY)

# ---- Flask ----
app = Flask(__name__)

# -------- CORS (DEV: fully permissive) --------
CORS(
    app,
    resources={r"/*": {"origins": "*"}},
    supports_credentials=True,
    allow_headers=["Content-Type", "Authorization"],
    expose_headers=["Content-Type"],
    methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
)

@app.after_request
def add_cors_headers(resp):
    origin = request.headers.get("Origin", "*")
    resp.headers["Access-Control-Allow-Origin"] = origin
    resp.headers["Vary"] = "Origin"
    resp.headers["Access-Control-Allow-Credentials"] = "true"
    req_headers = request.headers.get("Access-Control-Request-Headers", "Authorization, Content-Type")
    resp.headers["Access-Control-Allow-Headers"] = req_headers
    resp.headers["Access-Control-Allow-Methods"] = "GET,POST,PUT,DELETE,OPTIONS"
    return resp

# Catch-all OPTIONS so preflights never 404
@app.route("/<path:any_path>", methods=["OPTIONS"])
def catch_all_options(any_path):
    return ("", 204)

@app.get("/debug/origin")
def debug_origin():
    return jsonify({
        "origin": request.headers.get("Origin"),
        "referer": request.headers.get("Referer"),
        "host": request.headers.get("Host")
    })

# =========================
# SQLite (split DBs)
# =========================
USER_SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
  user TEXT NOT NULL,
  pmid TEXT NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('like','dislike')),
  query TEXT,
  ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS saved (
  user TEXT NOT NULL,
  pmid TEXT NOT NULL,
  title TEXT,
  takeaway_md TEXT,
  summary_md TEXT,
  ts TEXT NOT NULL,
  UNIQUE(user, pmid)
);
CREATE TABLE IF NOT EXISTS users (
  email TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  last_login TEXT
);
CREATE TABLE IF NOT EXISTS profiles (
  email TEXT PRIMARY KEY,
  specialty TEXT,
  practice TEXT,
  subinterests TEXT,          -- JSON array (canonical slugs)
  evidence_weights TEXT,      -- JSON
  recency_half_life_days INTEGER,
  updated_at TEXT,
  FOREIGN KEY(email) REFERENCES users(email)
);
"""
AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_codes (
  email TEXT NOT NULL,
  code TEXT NOT NULL,
  expires_at INTEGER NOT NULL
);
"""
INTERACTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS interactions (
  user   TEXT NOT NULL,
  pmid   TEXT NOT NULL,
  action TEXT NOT NULL,               -- 'like','dislike','save','share','view'
  context TEXT,                       -- JSON blob (e.g., {"source":"feed","title":"..."} )
  ts     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS interactions_user_ts ON interactions(user, ts DESC);
CREATE INDEX IF NOT EXISTS interactions_pmid_ts ON interactions(pmid, ts DESC);
"""

def _users_db():
    conn = sqlite3.connect(USERS_DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(USER_SCHEMA + AUTH_SCHEMA + INTERACTIONS_SCHEMA)
    return conn

def _articles_db():
    conn = sqlite3.connect(ARTICLES_DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn
    # We don't enforce schema here (your fetcher builds it), but we may ensure FTS exists at boot.

def _ensure_summary_cache_table():
    """Create summary cache table if it doesn't exist"""
    conn = _articles_db()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS summary_cache (
                pmid TEXT PRIMARY KEY,
                title TEXT,
                takeaway_md TEXT,
                summary_md TEXT,
                html TEXT,
                journal TEXT,
                pub_date TEXT,
                article_types TEXT,
                authors TEXT,
                created_at TEXT,
                source TEXT
            )
        """)
        conn.commit()
    finally:
        conn.close()

# Ensure summary cache table exists
_ensure_summary_cache_table()

def _now():
    return datetime.now(UTC).isoformat()

def _get_user():
    email = _current_user_email()
    if email:
        return email.strip()
    return (request.headers.get("X-User") or request.args.get("user") or "demo").strip() or "demo"

# ---------- FTS (BM25) helper ----------
def _bm25_query(conn: sqlite3.Connection, q: str, limit: int) -> list[tuple[str, float]]:
    """
    Return [(pmid, bm25_norm), ...] for a lexical search using the ARTICLES DB.
    Uses FTS5 table 'articles_fts' if present; otherwise crude LIKE fallback.
    """
    import re

    def _has_fts() -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='articles_fts'"
        ).fetchone()
        return bool(row)

    toks = re.findall(r"[A-Za-z0-9]+", (q or "").lower())
    match_q = " AND ".join(toks) if toks else ""

    if _has_fts() and match_q:
        rows = conn.execute(
            """
            SELECT a.pmid, bm25(articles_fts) AS r
            FROM articles_fts
            JOIN articles a ON a.rowid = articles_fts.rowid
            WHERE articles_fts MATCH ?
            ORDER BY r ASC
            LIMIT ?
            """,
            (match_q, limit)
        ).fetchall()
        out: list[tuple[str, float]] = []
        for pmid, r in rows:
            r = float(r if r is not None else 10.0)
            score = 1.0 / (1.0 + r)
            out.append((str(pmid), score))
        return out

    if not q:
        return []
    rows = conn.execute(
        """
        SELECT pmid,
               (CASE WHEN title    LIKE '%'||?||'%' THEN 1 ELSE 0 END) +
               (CASE WHEN abstract LIKE '%'||?||'%' THEN 2 ELSE 0 END) AS hits
        FROM articles
        WHERE title LIKE '%'||?||'%' OR abstract LIKE '%'||?||'%'
        ORDER BY hits DESC
        LIMIT ?
        """,
        (q, q, q, q, limit)
    ).fetchall()

    def _scale(h: int) -> float:
        return {0: 0.0, 1: 0.33, 2: 0.66, 3: 1.0}.get(int(h or 0), 0.0)

    return [(str(pmid), _scale(h)) for pmid, h in rows]

def _norm_minmax(values: dict[str, float], invert: bool = False) -> dict[str, float]:
    if not values:
        return {}
    vs = [v for v in values.values() if v is not None]
    lo, hi = min(vs), max(vs)
    out: dict[str, float] = {}
    for k, v in values.items():
        if hi == lo:
            out[k] = 1.0 if (invert and v <= lo) else 0.5
        else:
            x = (v - lo) / (hi - lo)
            out[k] = (1.0 - x) if invert else x
    return out

def _norm_reciprocal(values: dict[str, float]) -> dict[str, float]:
    return {k: 1.0 / (1.0 + max(0.0, v)) for k, v in values.items()}

# =========================
# Pinecone (lazy init)
# =========================
_pc = None
_index = None

def _ensure_index():
    global _pc, _index
    if _index is not None:
        return _index
    if not PINECONE_API_KEY:
        raise RuntimeError("PINECONE_API_KEY not set")
    _pc = Pinecone(api_key=PINECONE_API_KEY)
    try:
        _index = _pc.Index(PINECONE_INDEX)
        return _index
    except UnauthorizedException as e:
        raise RuntimeError("Pinecone unauthorized: check PINECONE_API_KEY or project/org permissions.") from e

# =========================
# Helper: normalize match
# =========================
def _match_to_dict(m: Any) -> Dict[str, Any]:
    md = getattr(m, "metadata", None)
    _id = getattr(m, "id", None)
    score = getattr(m, "score", None)
    if md is None and isinstance(m, dict):
        md = m.get("metadata"); _id = m.get("id"); score = m.get("score")
    if not isinstance(md, dict):
        md = {}
    return {
        "pmid": (md.get("pmid") or _id),
        "score": score,
        "title": md.get("title") or "",
        "journal": md.get("journal") or "",
        "pub_date": md.get("pub_date") or "",
        "article_types": md.get("article_types") or [],
        "mesh_terms": md.get("mesh_terms") or [],
    }

def _fetch_vector_metadata(pmid: str) -> Optional[Dict[str, Any]]:
    index = _ensure_index()
    fetched = index.fetch(ids=[pmid])  # v5 client
    vectors = getattr(fetched, "vectors", None)
    if vectors is None and hasattr(fetched, "to_dict"):
        vectors = fetched.to_dict().get("vectors", {})
    if not isinstance(vectors, dict):
        return None
    vec = vectors.get(pmid)
    if not vec:
        return None
    md = getattr(vec, "metadata", None)
    if md is None and isinstance(vec, dict):
        md = vec.get("metadata")
    if not isinstance(md, dict):
        md = {}
    return md

# =========================
# Embeddings
# =========================
def embed_query(text: str):
    if not USE_GEMINI:
        raise RuntimeError("GEMINI_API_KEY not set; cannot embed query.")
    # simple query embed
    res = genai.embed_content(model=EMBED_MODEL, content=text)
    emb = res["embedding"]
    if hasattr(emb, "__len__"):
        assert len(emb) == EMBED_DIM, f"Embedding dim {len(emb)} != expected {EMBED_DIM}"
    return emb

# =========================
# Auth helpers & routes
# =========================
def _sign(payload: str) -> str:
    sig = hmac.new(AUTH_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig).decode().rstrip("=")

def _make_token(email: str, ttl_sec: int = 30*24*3600) -> str:
    exp = int(time.time()) + ttl_sec
    payload = f"{email}.{exp}"
    sig = _sign(payload)
    return f"{payload}.{sig}"

def _verify_token(token: str) -> Optional[str]:
    try:
        email_and_exp, sig = token.rsplit(".", 1)
        email, exp = email_and_exp.rsplit(".", 1)
        if _sign(f"{email}.{exp}") != sig:
            return None
        if int(exp) < int(time.time()):
            return None
        return email
    except Exception:
        return None

def _current_user_email() -> Optional[str]:
    auth = request.headers.get("Authorization") or ""
    if auth.lower().startswith("bearer "):
        tok = auth.split(" ",1)[1].strip()
        return _verify_token(tok)
    return None

def _load_profile(email: Optional[str]) -> Dict[str, Any] | None:
    if not email:
        return None
    conn = _users_db()
    cur = conn.execute(
        "SELECT specialty, practice, subinterests, evidence_weights, recency_half_life_days "
        "FROM profiles WHERE email=?",
        (email,)
    )
    row = cur.fetchone(); conn.close()
    if not row:
        return None
    subints = json.loads(row[2]) if row[2] else []
    ew = json.loads(row[3]) if row[3] else {}
    half_life = int(row[4] or 180)
    return {
        "specialty": (row[0] or "").strip(),
        "practice": (row[1] or "").strip(),
        "subinterests": subints,
        "evidence_weights": ew,
        "recency_half_life_days": half_life
    }
from datetime import datetime, UTC
import json, secrets, time, traceback
from flask import request, jsonify

# === Users DB handle (make sure _users_db() exists and points to users.db) ===

@app.get("/me")
def me():
    email = _current_user_email()
    if not email:
        # 401 so the UI knows to show OTP login
        return jsonify({"error": "unauthorized"}), 401
    conn = _users_db()
    cur = conn.execute("SELECT email, created_at, last_login FROM users WHERE email=?", (email,))
    u = cur.fetchone()
    cur = conn.execute(
        "SELECT specialty, practice, subinterests, evidence_weights, recency_half_life_days, updated_at FROM profiles WHERE email=?",
        (email,)
    )
    p = cur.fetchone()
    conn.close()
    prof = None
    if p:
        prof = {
            "specialty": p[0],
            "practice": p[1],
            "subinterests": json.loads(p[2]) if p[2] else [],
            "evidence_weights": json.loads(p[3]) if p[3] else {},
            "recency_half_life_days": p[4],
            "updated_at": p[5],
        }
    return jsonify({
        "email": (u[0] if u else email),
        "created_at": (u[1] if u else None),
        "last_login": (u[2] if u else None),
        "profile": prof
    })

@app.route("/auth/start", methods=["POST", "OPTIONS"])
def auth_start():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        data = request.get_json(force=True) or {}
        email = (data.get("email") or "").strip().lower()
        if not email or "@" not in email:
            return jsonify({"error": "valid email required"}), 400
        code = f"{secrets.randbelow(1000000):06d}"
        expires = int(time.time()) + 600  # 10 minutes
        conn = _users_db()
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS auth_codes (email TEXT, code TEXT, expires_at INTEGER, PRIMARY KEY(email))")
            conn.execute("DELETE FROM auth_codes WHERE email=?", (email,))
            conn.execute("INSERT INTO auth_codes (email, code, expires_at) VALUES (?,?,?)", (email, code, expires))
        conn.close()
        # DEV: log code to server output instead of emailing
        app.logger.warning(f"[DEV-LOGIN] OTP for {email}: {code} (valid 10 min)")
        return jsonify({"ok": True, "dev": True})
    except Exception as e:
        app.logger.error("AUTH_START ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": "auth start failed"}), 500

@app.route("/auth/verify", methods=["POST", "OPTIONS"])
def auth_verify():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        data = request.get_json(force=True) or {}
        email = (data.get("email") or "").strip().lower()
        code  = (data.get("code") or "").strip()
        if not email or not code:
            return jsonify({"error": "email and code required"}), 400

        conn = _users_db()
        cur = conn.execute("SELECT code, expires_at FROM auth_codes WHERE email=?", (email,))
        row = cur.fetchone()
        if not row:
            conn.close()
            return jsonify({"error": "code not found"}), 400
        real_code, exp = row
        if int(time.time()) > int(exp):
            conn.close()
            return jsonify({"error": "code expired"}), 400
        if code != real_code:
            conn.close()
            return jsonify({"error": "invalid code"}), 400

        now = datetime.now(UTC).isoformat()
        with conn:
            conn.execute(
                "INSERT INTO users (email, created_at, last_login) VALUES (?,?,?) "
                "ON CONFLICT(email) DO UPDATE SET last_login=excluded.last_login",
                (email, now, now)
            )
            conn.execute("DELETE FROM auth_codes WHERE email=?", (email,))
        conn.close()

        token = _make_token(email)
        return jsonify({"ok": True, "token": token})
    except Exception as e:
        app.logger.error("AUTH_VERIFY ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": "auth verify failed"}), 500

@app.route("/auth/login", methods=["POST", "OPTIONS"])
def auth_login():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        data = request.get_json(force=True) or {}
        email = (data.get("email") or "").strip().lower()
        password = (data.get("password") or "").strip()
        
        if not email or "@" not in email:
            return jsonify({"error": "valid email required"}), 400
        if not password:
            return jsonify({"error": "password required"}), 400

        # In demo mode, any password works - just create/update user
        now = datetime.now(UTC).isoformat()
        conn = _users_db()
        with conn:
            conn.execute(
                "INSERT INTO users (email, created_at, last_login) VALUES (?,?,?) "
                "ON CONFLICT(email) DO UPDATE SET last_login=excluded.last_login",
                (email, now, now)
            )
        conn.close()

        token = _make_token(email)
        return jsonify({"ok": True, "token": token})
    except Exception as e:
        app.logger.error("AUTH_LOGIN ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": "auth login failed"}), 500

@app.route("/me/profile", methods=["PUT", "OPTIONS"])
def update_profile():
    if request.method == "OPTIONS":
        return ("", 204)
    email = _current_user_email()
    if not email:
        return jsonify({"error": "unauthorized"}), 401

    data = request.get_json(force=True) or {}
    specialty = (data.get("specialty") or "").strip()
    practice  = (data.get("practice") or "").strip()
    ui_topics = data.get("subinterests") or []

    # Map UI labels -> canonical concept slugs
    slugs, unknown = normalize_topics(ui_topics)

    ew   = data.get("evidence_weights") or {}
    half = int(data.get("recency_half_life_days") or 180)
    now  = datetime.now(UTC).isoformat()

    conn = _users_db()
    with conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS profiles ("
            "email TEXT PRIMARY KEY, specialty TEXT, practice TEXT, subinterests TEXT, evidence_weights TEXT, recency_half_life_days INTEGER, updated_at TEXT)"
        )
        conn.execute(
            "INSERT INTO profiles (email, specialty, practice, subinterests, evidence_weights, recency_half_life_days, updated_at) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(email) DO UPDATE SET "
            "specialty=excluded.specialty, practice=excluded.practice, subinterests=excluded.subinterests, "
            "evidence_weights=excluded.evidence_weights, recency_half_life_days=excluded.recency_half_life_days, updated_at=excluded.updated_at",
            (email, specialty, practice, json.dumps(slugs), json.dumps(ew), half, now)
        )
    conn.close()
    return jsonify({"ok": True, "updated_at": now, "stored_subinterests": slugs, "unknown_labels": unknown})
# =========================
# Concept helpers (from ARTICLES DB)
# =========================
def _fetch_concepts_for(pmids: list[str]) -> dict[str, list[str]]:
    """Return pmid -> list of concept slugs (lowercased) from article_concepts in articles.db."""
    if not pmids:
        return {}
    conn = _articles_db()
    out: dict[str, list[str]] = {}
    CHUNK = 500
    for i in range(0, len(pmids), CHUNK):
        chunk = pmids[i:i+CHUNK]
        q = f"""
            SELECT pmid, concept
            FROM article_concepts
            WHERE pmid IN ({",".join(["?"]*len(chunk))})
        """
        for p, c in conn.execute(q, chunk).fetchall():
            out.setdefault(str(p), []).append((c or "").lower())
    conn.close()
    return out

# --- Personalisation helpers ---
TYPE_ALIASES = {
    "Guideline": ["Guideline", "Practice Guideline"],
    "Meta-Analysis": ["Meta-Analysis"],
    "Systematic Review": ["Systematic Review"],
    "Randomized Controlled Trial": ["Randomized Controlled Trial"],
}

SPECIALTY_HINTS = {
    "MSK radiology": [
        "rotator cuff","cartilage","meniscus","acl","osteochondral","bone tumor",
        "arthrosis","enthesis","tendon","foot","ankle"
    ],
    "Diagnostic neuroradiology": [
        "stroke","ischemic","hemorrhage","glioma","epilepsy",
        "demyelinating","multiple sclerosis","spine","infection"
    ],
    "Interventional neuroradiology": [
        "aneurysm","flow diverter","stent retriever","thrombectomy","avm","dural fistula","carotid stent"
    ],
}

def parse_year_month_day(s: str):
    s = (s or "").strip()
    if not s: return None
    for fmt in ("%Y %b %d", "%Y %b", "%Y"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            pass
    return None

def compute_personal_score(
    item: Dict[str, Any],
    base_score: float,
    ew: Dict[str, float],
    interests: List[str],
    half_life: int,
    specialty: str
) -> Tuple[float, Dict[str, Any]]:
    base = float(base_score or 0.0)

    # Evidence boost
    types = item.get("article_types") or []
    ev_weight = 0.0
    ev_matched: List[str] = []
    for t, w in (ew or {}).items():
        aliases = TYPE_ALIASES.get(t, [t])
        if any(tt in types for tt in aliases):
            ev_weight = max(ev_weight, float(w))
            ev_matched.extend([tt for tt in aliases if tt in types])
    ev_scaled = ev_weight * 0.25  # cap contribution

    # Interest boost (UI topics / concept slugs match in title/mesh)
    title = (item.get("title") or "").lower()
    mesh  = " ".join(item.get("mesh_terms") or []).lower()
    hits = 0
    matched_interests: List[str] = []
    for kw in (interests or []):
        k = kw.lower().strip()
        if k and (k in title or k in mesh):
            hits += 1
            matched_interests.append(kw)
    per_hit = 0.2
    int_scaled = min(hits, 3) * per_hit

    # Specialty hint — disabled by default
    spec_boost = 0.0
    spec_hit = None

    # Recency decay → up to +0.5
    max_recency_boost = 0.5
    dt = parse_year_month_day(item.get("pub_date") or "")
    recency_days = None
    decay = 0.0
    if dt:
        dt = dt.replace(tzinfo=UTC)
        now_utc = datetime.now(UTC)
        recency_days = max((now_utc - dt).days, 0)
        half = max(int(half_life or 180), 1)
        decay = math.exp(-math.log(2) * recency_days / half)
    rec_scaled = decay * max_recency_boost

    final_score = base + ev_scaled + int_scaled + spec_boost + rec_scaled
    breakdown = {
        "base_score": base,
        "evidence": {
            "matched_types": sorted(list(set(ev_matched))),
            "user_weight_max": ev_weight,
            "scale": 0.25,
            "scaled_boost": ev_scaled,
        },
        "interests": {
            "matched_interests": matched_interests,
            "hits": hits,
            "per_hit_boost": per_hit,
            "scaled_boost": int_scaled,
        },
        "specialty": {
            "specialty": specialty,
            "matched_hint": spec_hit,
            "scaled_boost": spec_boost,
        },
        "recency": {
            "pub_date": item.get("pub_date") or "",
            "days_since_pub": recency_days,
            "half_life_days": int(half_life or 180),
            "decay": decay,
            "max_boost": max_recency_boost,
            "scaled_boost": rec_scaled,
        },
        "final_personal_score": final_score,
    }
    return final_score, breakdown

# --- Markdown → HTML (minimal) ---
def _md_to_html(md: str) -> str:
    if not md: return ""
    s = md
    s = re.sub(r"^###\s?(.*)$", r"<h4>\1</h4>", s, flags=re.M)
    s = re.sub(r"^##\s?(.*)$",  r"<h4>\1</h4>", s, flags=re.M)
    s = re.sub(r"^#\s?(.*)$",   r"<h3>\1</h3>", s, flags=re.M)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\*(.+?)\*",     r"<em>\1</em>", s)
    s = re.sub(r"^- (.+)$", r"<li>\1</li>", s, flags=re.M)
    s = re.sub(r"(<li>[\s\S]*?</li>)(?!\s*<li>)", r"<ul>\1</ul>", s)
    s = re.sub(r"(^|\n)([^\n<][^\n<]+)(?=\n|$)", r"\1<p>\2</p>", s)
    return s

# --- Authors helpers ---
def _normalize_authors(authors_raw) -> list[str]:
    if not authors_raw:
        return []
    out = []
    if isinstance(authors_raw, str):
        parts = re.split(r";| \s*(?<=\w),\s*(?=[A-Z])", authors_raw)
        for p in parts:
            s = p.strip()
            if s:
                out.append(s)
        return out

    if isinstance(authors_raw, list):
        for a in authors_raw:
            if isinstance(a, str):
                s = a.strip()
                if s:
                    out.append(s)
            elif isinstance(a, dict):
                last = (a.get("LastName") or a.get("last") or a.get("family") or "").strip()
                first = (a.get("ForeName") or a.get("first") or a.get("given") or "").strip()
                initials = (a.get("Initials") or "").strip()
                if last and first:
                    out.append(f"{first} {last}")
                elif last and initials:
                    out.append(f"{initials} {last}")
                elif last:
                    out.append(last)
    return out

def _first_author_lastname(authors: list[str]) -> str:
    if not authors:
        return ""
    first = authors[0].strip()
    if "," in first:
        return first.split(",", 1)[0].strip()
    toks = first.split()
    if len(toks) == 1:
        return toks[0]
    return toks[-1]

# --- Summarisation models ---
def summarise_with_gemini_struct(title: str, abstract: str, journal: str, pub_date: str, pmid: str, authors: list[str] | None = None, first_author_last: str = "") -> Dict[str, str]:
    prompt = f"""
Summarise this PubMed abstract for a physician. Use ONLY the provided title+abstract. Do NOT invent data. Conversational and concise. If there is infrequently used term, clarify in brackets. 

Return STRICT JSON with keys:
- "takeaway_md": Start with "{first_author_last}" followed by the most important finding <mark> ... </mark>.
- "summary_md": four concise bullets:
  • Brief study design
  • Detailed result 
  • Why is this important to a Neurologist
  • Citation: {journal}, {pub_date}. PMID: {pmid}

Rules:
- **Bold** all numerical results.
- No code fences/backticks.
- Output ONLY valid JSON.

TITLE: {title}

ABSTRACT:
{abstract[:12000]}
"""
    resp = gmodel.generate_content(prompt)
    text = (resp.text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            return json.loads(m.group(0))
        raise

def _coerce_md(val) -> str:
    """Make whatever the model returned into a single clean markdown string."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        # Flatten nested lists
        parts = []
        for x in val:
            s = _coerce_md(x)
            if s:
                parts.append(s)
        return " ".join(parts).strip()
    if isinstance(val, dict):
        # Turn small dicts into 'key: value' lines
        parts = []
        for k, v in val.items():
            s = _coerce_md(v)
            if s:
                parts.append(f"{k}: {s}")
        return "\n".join(parts).strip()
    return str(val).strip()

def summarise_with_openai(title: str, abstract: str, journal: str, pub_date: str, pmid: str) -> Dict[str, str]:
    if not USE_OPENAI:
        return {}
    sys = (
        "Summarise the given PubMed title+abstract for a radiologist. "
        "Use only provided text; no inventions. Output JSON with keys takeaway_md and summary_md. "
        "Wrap key clause in <mark>…</mark> and bold numbers."
    )
    user = f"TITLE: {title}\n\nABSTRACT:\n{abstract[:12000]}\n\nJournal: {journal} | Date: {pub_date} | PMID: {pmid}"
    r = oai.chat.completions.create(
        model=OPENAI_SUMMARY_MODEL,
        messages=[{"role": "system", "content": sys}, {"role": "user", "content": user}],
        temperature=0.2,
        response_format={"type": "json_object"},
    )
    try:
        return json.loads(r.choices[0].message.content or "{}")
    except Exception:
        return {"takeaway_md": f"<mark>{title}</mark>", "summary_md": r.choices[0].message.content or ""}

# =========================
# Small arg parsers
# =========================
def _arg_int(args, key: str, default: int) -> int:
    v = args.get(key, default)
    try:
        return int(v)
    except Exception:
        return default

# =========================
# Debug routes
# =========================
@app.get("/debug/env")
def debug_env():
    def mask(v): 
        return (v[:4] + "…" + v[-4:]) if v and len(v) > 8 else ("****" if v else None)
    return {
        "loaded_paths": loaded_paths,
        "cwd": os.getcwd(),
        "ARTICLES_DB_PATH": ARTICLES_DB_PATH,
        "USERS_DB_PATH": USERS_DB_PATH,
        "PINECONE_INDEX": PINECONE_INDEX,
        "PINECONE_API_KEY_set": bool(PINECONE_API_KEY),
        "GEMINI_API_KEY_set": bool(GEMINI_API_KEY),
        "EMBED_DIM": EMBED_DIM,
    }

@app.get("/debug/headers")
def debug_headers():
    auth = request.headers.get("Authorization", "")
    return jsonify({
        "authorization_header_present": bool(auth),
        "authorization_preview": (auth[:16] + "…" + auth[-8:]) if len(auth) > 24 else auth or None,
        "x_user": request.headers.get("X-User"),
    })

def _decode_token_fields(tok: str):
    try:
        email_and_exp, sig = tok.rsplit(".", 1)
        email, exp = email_and_exp.rsplit(".", 1)
        return email, int(exp), sig
    except Exception:
        return None, None, None

@app.get("/debug/auth")
def debug_auth():
    auth = request.headers.get("Authorization") or ""
    token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
    email, exp, sig = _decode_token_fields(token) if token else (None, None, None)
    now = int(time.time())
    valid_sig = False
    if email and exp and sig:
        try:
            valid_sig = (_sign(f"{email}.{exp}") == sig)
        except Exception:
            valid_sig = False
    return jsonify({
        "has_header": bool(auth),
        "token_len": len(token) if token else 0,
        "parsed_email": email,
        "parsed_exp": exp,
        "exp_in_seconds": (exp - now) if exp else None,
        "sig_valid": valid_sig,
        "verify_result": _verify_token(token) if token else None,
        "resolved_user": _get_user(),
        "auth_secret_preview": (os.environ.get("AUTH_SECRET") or "")[:4] + "…",
    })

@app.route("/debug/feed", methods=["GET", "OPTIONS"])
def debug_feed():
    try:
        # Allow explicit user override via ?user_email=, else use current user
        email = request.args.get("user_email") or _current_user_email()

        # Clone args and force explanations
        args = dict(request.args)
        args["explain"] = "true"
        args["debug"] = "true"

        payload = _run_feed_pipeline(args, email_override=email)
        return jsonify(payload)
    except Exception as e:
        app.logger.error("DEBUG FEED ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": f"debug feed failed: {e}"}), 500

@app.get("/health")
def health():
    return jsonify({"status": "ok", "index": PINECONE_INDEX})

# =========================
# Search & feed
# =========================
def _bm25_match_query(text: str) -> str:
    toks = re.findall(r"[A-Za-z0-9]+", (text or "").lower())
    return " AND ".join(toks) if toks else ""

@app.get("/search")
def search():
    try:
        q = (request.args.get("q") or "").strip()
        if not q:
            return jsonify({"error": "missing q"}), 400
        topn = _arg_int(request.args, "k", 5)
        explain_flag = (str(request.args.get("explain","")).lower() in ("1","true","yes"))

        # Server-driven personalization
        email = _current_user_email()
        prof = _load_profile(email)
        specialty = (prof or {}).get("specialty", "")
        interests = (prof or {}).get("subinterests", [])
        ew        = (prof or {}).get("evidence_weights", {})
        half_life = int((prof or {}).get("recency_half_life_days", 180))

        # Embed + ANN
        q_emb = embed_query(q)
        index = _ensure_index()
        res = index.query(vector=q_emb, top_k=max(topn, 50), include_metadata=True)
        matches = getattr(res, "matches", None)
        if matches is None and isinstance(res, dict):
            matches = res.get("matches", [])
        matches = matches or []
        items = [_match_to_dict(m) for m in matches]

        # Personalised rerank (+ optional explanation)
        explained_items = []
        for it in items:
            final_p, breakdown = compute_personal_score(
                it, it.get("score"),
                ew=ew, interests=interests, half_life=half_life, specialty=specialty
            )
            it["_p"] = final_p
            if explain_flag:
                it["personal_score"] = final_p
                it["explain"] = breakdown
            explained_items.append(it)

        explained_items.sort(key=lambda x: x["_p"], reverse=True)
        out = explained_items[:topn]
        for it in out:
            it.pop("_p", None)

        resp = {"query": q, "results": out}
        if explain_flag:
            resp["profile"] = {
                "specialty": specialty,
                "interests": interests,
                "evidence_weights": ew,
                "recency_half_life_days": half_life,
                "has_profile": bool(prof)
            }
        return jsonify(resp)
    except Exception as e:
        app.logger.error("SEARCH ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": f"search failed: {e}"}), 500

def _run_feed_pipeline(args, email_override: Optional[str] = None) -> Dict[str, Any]:
    # ---- Tunables
    topn     = _arg_int(args, "k", 5)           # renamed to avoid shadowing
    lam      = float(args.get("lambda", 0.3))
    w_sem    = float(args.get("w_sem", 0.5))
    w_bm25   = float(args.get("w_bm25", 0.5))
    top_k_pc = _arg_int(args, "top_k_pc", 80)
    top_k_bm = _arg_int(args, "top_k_bm", 100)
    explain  = (str(args.get("explain", "")).lower() in ("1","true","yes"))
    fuse     = str(args.get("fuse", "linear")).lower()  # 'linear' or 'rrf' or 'auto'
    rrf_k    = float(args.get("rrf_k", 60))
    SAFE_SEM_CAP = float(args.get("safe_sem_cap", 0.85))

    MIN_BM25_FOR_CANDIDATE = float(args.get("min_bm25_for_candidate", 0.0))
    MIN_BM25_FOR_BOOSTS    = float(args.get("min_bm25_for_boosts",    1.0))

    # ---- Profile
    email = email_override if email_override is not None else _current_user_email()
    prof  = _load_profile(email) if email else None
    specialty = (prof or {}).get("specialty", "")
    interests = [(x or "").lower() for x in (prof or {}).get("subinterests", [])]
    ew        = (prof or {}).get("evidence_weights", {})
    half_life = int((prof or {}).get("recency_half_life_days", 180))

    # ---- Seeds
    seeds: List[str] = [kw.strip() for kw in (interests or [])[:4] if kw.strip()]
    if specialty:
        seeds.append(specialty)
    if not seeds:
        seeds = ["radiology"]

    # ---- Debug meta
    search_meta = {
        "user_email": email,
        "executed_at": datetime.now(UTC).isoformat(),
        "bm25": {
            "index": "articles_fts",
            "top_k": top_k_bm,
            "terms": []
        },
        "semantic": {
            "index": PINECONE_INDEX,
            "embedding_model": EMBED_MODEL,
            "top_k": top_k_pc,
            "terms": []
        },
        "fusion": {
            "mode": (fuse or "linear"),
            "weights": {"bm25": w_bm25, "semantic": w_sem},
            "rrf_k": rrf_k
        }
    }

    # ---- Pool candidates (semantic + BM25)
    pooled: Dict[str, dict] = {}
    conn = _articles_db()

    for seed in seeds:
        try:
            search_meta["semantic"]["terms"].append({"seed": seed, "query_text": seed})
        except Exception:
            pass
        try:
            match_q = _bm25_match_query(seed)
            search_meta["bm25"]["terms"].append({"seed": seed, "match_query": match_q})
        except Exception:
            pass

        # Semantic
        try:
            q_emb = embed_query(seed)
            index = _ensure_index()
            res   = index.query(vector=q_emb, top_k=top_k_pc, include_metadata=True)
            matches = getattr(res, "matches", None) or []
            if isinstance(res, dict):
                matches = res.get("matches", []) or []
            for m in matches:
                it = _match_to_dict(m)
                pmid = str(it.get("pmid"))
                if not pmid:
                    continue
                base = float(it.get("score") or 0.0)
                slot = pooled.setdefault(pmid, {"pmid": pmid})
                slot.update({k: it.get(k) for k in ("title","journal","pub_date","article_types","mesh_terms")})
                prev_sem = float(slot.get("s_sem", 0.0))
                slot["s_sem"] = max(prev_sem, base)
        except Exception as e:
            app.logger.warning("FEED Pinecone seed '%s' failed: %s", seed, e)

        # BM25
        try:
            for pmid, s in _bm25_query(conn, seed, top_k_bm):
                slot = pooled.setdefault(pmid, {"pmid": pmid})
                slot["s_bm25"] = max(float(slot.get("s_bm25", 0.0)), float(s))
        except Exception as e:
            app.logger.warning("FEED BM25 seed '%s' failed: %s", seed, e)

    conn.close()

    # ---- Normalize each channel (min-max)
    def _minmax(d: Dict[str, float]) -> Dict[str, float]:
        if not d:
            return {}
        vals = [float(v) for v in d.values()]
        lo, hi = min(vals), max(vals)
        if hi == lo:
            return {kk: 1.0 for kk in d}
        return {kk: (float(d[kk]) - lo) / (hi - lo) for kk in d}

    pc_raw  = {p: float(it.get("s_sem", 0.0))  for p, it in pooled.items() if "s_sem"  in it}
    bm_raw  = {p: float(it.get("s_bm25", 0.0)) for p, it in pooled.items() if "s_bm25" in it}
    pc_norm = _minmax(pc_raw)
    bm_norm = _minmax(bm_raw)

    # ---- RRF helpers (rank → score = 1/(k + rank))
    def _rank_map(score_dict: Dict[str, float]) -> Dict[str, int]:
        items = [(k, float(v)) for k, v in score_dict.items()]
        items.sort(key=lambda kv: float(kv[1]), reverse=True)
        return {k: i+1 for i, (k, _) in enumerate(items)}

    def _rrf_from_ranks(ranks: Dict[str, int], K: float) -> Dict[str, float]:
        return {k: 1.0 / (K + r) for k, r in ranks.items()}

    def _minmax_any(d: Dict[str, float]) -> Dict[str, float]:
        if not d:
            return {}
        vals = list(d.values())
        lo, hi = min(vals), max(vals)
        if hi == lo:
            return {k: 1.0 for k in d}
        return {k: (v - lo) / (hi - lo) for k, v in d.items()}

    pc_ranks    = _rank_map(pc_raw)
    bm_ranks    = _rank_map(bm_raw)
    pc_rrf_norm = _minmax_any(_rrf_from_ranks(pc_ranks, rrf_k))
    bm_rrf_norm = _minmax_any(_rrf_from_ranks(bm_ranks, rrf_k))

    # Auto fuse selection
    if fuse == "auto":
        pc_top = [k for k, _ in sorted(pc_raw.items(), key=lambda kv: float(kv[1]), reverse=True)[:50]]
        bm_top = [k for k, _ in sorted(bm_raw.items(), key=lambda kv: float(kv[1]), reverse=True)[:50]]
        s1, s2 = set(pc_top), set(bm_top)
        overlap = (len(s1 & s2) / max(1, len(s1 | s2))) if (s1 or s2) else 0.0

        sparsity = (len(pc_raw) == 0) or (len(bm_raw) == 0)
        skew_sem = (max(pc_norm.values(), default=0.0) > 0.95 and sum(1 for v in pc_norm.values() if v > 0.7) <= 3)
        skew_bm  = (max(bm_norm.values(), default=0.0) > 0.95 and sum(1 for v in bm_norm.values() if v > 0.7) <= 3)

        use_rrf = sparsity or (overlap < 0.15) or skew_sem or skew_bm
        fuse_mode = "rrf" if use_rrf else "linear"
        fuse_reason = (
            "sparse" if sparsity else
            ("low-overlap" if overlap < 0.15 else ("skew-sem" if skew_sem else "skew-bm"))
        )
    else:
        fuse_mode = fuse
        fuse_reason = "manual"

    # ---- Concept gating (from articles.db)
    all_pmids = list(pooled.keys())
    concepts_map = _fetch_concepts_for(all_pmids)

    # simple canon helpers
    def _canon_text(s: str) -> str:
        x = (s or "").strip().lower()
        x = re.sub(r"[^\w]+", "-", x)
        x = re.sub(r"-{2,}", "-", x).strip("-")
        return x

    def _canon_concepts_set(items):
        def _canon_slug_local(s):
            x = (s or "").strip().lower()
            for p in ("mesh:", "device:", "procedure:", "topic:"):
                if x.startswith(p):
                    x = x[len(p):]
                    break
            x = re.sub(r"[^\w]+", "-", x)
            x = re.sub(r"-{2,}", "-", x).strip("-")
            return x

        _ALIASES = {
            "intracranial-aneurysm": "aneurysm",
            "cerebral-aneurysm": "aneurysm",
            "flow-diverter": "flow-diversion",
            "stent-retriever": "thrombectomy",
            "carotid-stent": "carotid-stenting",
        }

        out = set()
        for it in (items or []):
            c = _canon_slug_local(it)
            fam = _ALIASES.get(c, c)
            if fam:
                out.add(fam)
        return out

    interest_set = _canon_concepts_set(interests)
    canon_concepts_map: Dict[str, set] = {p: _canon_concepts_set(v) for p, v in concepts_map.items()}

    def overlap_count(pmid: str) -> int:
        cs = canon_concepts_map.get(pmid, set())
        return len(cs & interest_set)

    SPECIALTY_FAMILY_HINTS = {
        "msk-radiology": {
            "rotator-cuff","meniscus","acl","tendon","osteochondral","bone-tumor","arthrosis","cartilage","foot","ankle"
        },
        "diagnostic-neuroradiology": {
            "stroke","ischemic","hemorrhage","glioma","epilepsy","multiple-sclerosis","spine","infection"
        },
        "interventional-neuroradiology": {
            "aneurysm","flow-diversion","thrombectomy","avm","dural-fistula","carotid-stenting"
        },
    }

    spec_key = _canon_text(specialty)
    spec_fams = set()
    for spec_name, fams in SPECIALTY_FAMILY_HINTS.items():
        if spec_name in spec_key:
            spec_fams = fams
            break

    BM25_OVERRIDE_NORM   = 0.90
    OUT_OF_FAMILY_PENALTY = -1.20
    WEAK_PENALTY          = -0.40

    def specialty_gate(pmid: str, bm25_norm: float) -> tuple[bool, float, str]:
        if not spec_fams:
            return True, 0.0, "no-specialty"
        arts = canon_concepts_map.get(pmid, set())
        hit = len(arts & spec_fams) > 0
        if hit:
            return True, 0.0, "in-family"
        if bm25_norm >= BM25_OVERRIDE_NORM:
            return True, WEAK_PENALTY, "out-of-family-allowed-by-strong-bm25"
        return False, OUT_OF_FAMILY_PENALTY, "out-of-family-excluded"

    # ---- Fusion + hard filters
        # ---- Fusion + hard filters
    candidates: List[dict] = []
    for pmid, it in pooled.items():
        s_sem_n  = pc_norm.get(pmid, 0.0)
        s_bm25_n = bm_norm.get(pmid, 0.0)

        # RRF or linear channel scores
        if fuse_mode == "rrf":
            s_sem_f  = pc_rrf_norm.get(pmid, 0.0)
            s_bm25_f = bm_rrf_norm.get(pmid, 0.0)
        else:
            s_sem_f  = s_sem_n
            s_bm25_f = s_bm25_n

        # safety cap on semantic contribution
        if s_sem_f > SAFE_SEM_CAP:
            s_sem_f = SAFE_SEM_CAP

        # Linear fusion before boosts
        fused = w_sem * s_sem_f + w_bm25 * s_bm25_f

        # Basic concept overlap
        oc = overlap_count(pmid)

        # --- NEW GATE 1: require at least small BM25 to consider the doc at all
        if s_bm25_n < MIN_BM25_FOR_CANDIDATE:
            # skip entirely—no boosts, no candidate
            if explain:
                it["explain"] = {
                    "fusion": {
                        "mode": fuse_mode,
                        "reason": fuse_reason,
                        "sem_norm": s_sem_f,
                        "bm25_norm": s_bm25_f,
                        "fused_before_concepts": fused
                    },
                    "filters": {
                        "dropped": True,
                        "reason": f"bm25_norm<{MIN_BM25_FOR_CANDIDATE:.2f}"
                    }
                }
            continue

        # --- Concept boost (reduced) — only if BM25 clears the stronger threshold
        if oc >= 1 and s_bm25_n >= MIN_BM25_FOR_BOOSTS:
            concept_boost = 0.20 + 0.10 * (oc - 1)   # was 0.35 + 0.20*(oc-1)
            concept_boost = min(concept_boost, 0.40) # cap (was 0.75)
        else:
            concept_boost = 0.0

        # Specialty gate (unchanged)
        passed_specialty, spec_pen, spec_reason = specialty_gate(pmid, s_bm25_n)
        if not passed_specialty:
            if explain:
                it["explain"] = it.get("explain", {})
                it["explain"]["filters"] = {
                    "passed_concept_gate": (oc >= 1),
                    "reason": spec_reason
                }
            continue

        fused2 = fused + concept_boost + spec_pen

        # Compute personalization on fused2
        personal, breakdown = compute_personal_score(
            it, fused2, ew=ew, interests=interests, half_life=half_life, specialty=specialty
        )

        # --- NEW GATE 2: suppress recency boost unless BM25 clears stronger threshold
        if s_bm25_n < MIN_BM25_FOR_BOOSTS:
            # subtract whatever recency added
            rb = float(breakdown["recency"].get("scaled_boost") or 0.0)
            personal -= rb
            breakdown["recency"]["scaled_boost"] = 0.0
            breakdown["recency"]["suppressed_for_low_bm25"] = True

        it["_p"]            = float(personal)
        it["base_score"]    = fused2
        it["s_sem_norm"]    = s_sem_n
        it["s_bm25_norm"]   = s_bm25_n

        if explain:
            fuse_info = {
                "mode": fuse_mode,
                "reason": fuse_reason,
                "sem_norm": s_sem_f,
                "bm25_norm": s_bm25_f,
                "fused_before_concepts": fused,
                "concept_overlap": oc,
                "concept_boost": concept_boost,
                "specialty_penalty": spec_pen,
                "fused_after_concepts": fused2,
                "bm25_thresholds": {
                    "min_candidate": MIN_BM25_FOR_CANDIDATE,
                    "min_boosts": MIN_BM25_FOR_BOOSTS
                }
            }
            if fuse_mode == "rrf":
                fuse_info["rrf_k"] = rrf_k

            it["explain"] = {
                "fusion": fuse_info,
                "personal": breakdown,
            }

        candidates.append(it)

    limit = max(50, topn * 4)
    pool = sorted(candidates, key=lambda x: x["_p"], reverse=True)[:limit]
    chosen: List[dict] = []
    while pool and len(chosen) < topn:
        best = None; best_score = -1e9
        for cand in pool:
            # simple title Jaccard similarity for MMR
            ta = set((cand.get("title") or "").lower().split())
            red = 0.0
            for c in chosen:
                tb = set((c.get("title") or "").lower().split())
                if not ta or not tb:
                    continue
                inter = len(ta & tb); union = len(ta | tb)
                sim = (inter / union) if union else 0.0
                if sim > red:
                    red = sim
            mmr = cand["_p"] - lam * red
            if mmr > best_score:
                best_score = mmr; best = cand
        chosen.append(best)
        pool.remove(best)

    for it in chosen:
        it.pop("_p", None)
        if explain:
            it.setdefault("explain", {})
            it["explain"].setdefault("search", search_meta)

    out_payload = {
        "results": chosen,
        "seeds": seeds,
        "profile": {
            "has_profile": bool(prof),
            "specialty": specialty,
            "interests": interests[:6],
            "recency_half_life_days": half_life
        }
    }
    if explain:
        out_payload["explain"] = {"search": search_meta}
    return out_payload

@app.get("/feed")
def feed():
    try:
        payload = _run_feed_pipeline(request.args, email_override=_current_user_email())
        return jsonify(payload)
    except Exception as e:
        app.logger.error("FEED ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": f"feed failed: {e}"}), 500

# =========================
# Summarise
# =========================
@app.get("/summarise")
def summarise():
    try:
        pmid = (request.args.get("pmid") or "").strip()
        if not pmid:
            return jsonify({"error": "missing pmid"}), 400

        user = _get_user()

        # 1) Check cache first (most efficient)
        conn_a = _articles_db()
        cache_row = conn_a.execute(
            "SELECT title, takeaway_md, summary_md, html, journal, pub_date, article_types, authors, source FROM summary_cache WHERE pmid=?",
            (pmid,)
        ).fetchone()
        
        if cache_row:
            title, takeaway_md, summary_md, html, journal, pub_date, article_types_str, authors_str, source = cache_row
            conn_a.close()
            
            # Parse JSON fields
            try:
                article_types = json.loads(article_types_str) if article_types_str else []
            except:
                article_types = []
            try:
                authors = json.loads(authors_str) if authors_str else []
            except:
                authors = []
                
            return jsonify({
                "pmid": pmid,
                "title": title or "",
                "journal": journal or "",
                "pub_date": pub_date or "",
                "article_types": article_types,
                "takeaway_md": takeaway_md or "",
                "summary_md": summary_md or "",
                "html": html or "<p>No summary available.</p>",
                "source": "cache",
                "authors": authors
            })
        
        conn_a.close()

        # 2) Check user's saved summary (legacy compatibility)
        conn_u = _users_db()
        cur = conn_u.execute(
            "SELECT title, takeaway_md, summary_md FROM saved WHERE user=? AND pmid=?",
            (user, pmid)
        )
        row = cur.fetchone()
        conn_u.close()
        if row:
            title_s, takeaway_s, summary_s = row
            takeaway_s = (takeaway_s or "").strip()
            summary_s  = (summary_s or "").strip()
            html = _md_to_html(summary_s) if summary_s else ""
            if not html and takeaway_s:
                html = f"<p>{takeaway_s}</p>"
            return jsonify({
                "pmid": pmid,
                "title": title_s or "",
                "takeaway_md": takeaway_s,
                "summary_md": summary_s,
                "html": html or "<p>No summary available.</p>",
                "source": "saved"
            })

        # 3) fetch metadata to summarise
        md = _fetch_vector_metadata(pmid) or {}
        title    = (md.get("title") or "").strip()
        abstract = (md.get("abstract") or "").strip()
        journal  = md.get("journal") or ""
        pub_date = md.get("pub_date") or ""
        article_types = md.get("article_types") or []
        authors_raw = md.get("authors")

        # Fallback to ARTICLES DB for authors (and for title/abstract if needed)
        if not authors_raw or not (title or abstract):
            conn_a = _articles_db()
            # Does articles table have authors?
            row = conn_a.execute("PRAGMA table_info(articles)").fetchall()
            has_authors = any((r[1] or "").lower() == "authors" for r in row)
            cols = "title, abstract, journal, pub_date" + (", authors" if has_authors else "")
            r2 = conn_a.execute(f"SELECT {cols} FROM articles WHERE pmid=?", (pmid,)).fetchone()
            conn_a.close()
            if r2:
                t_idx, a_idx, j_idx, d_idx = 0, 1, 2, 3
                if not title:    title = (r2[t_idx] or "").strip()
                if not abstract: abstract = (r2[a_idx] or "").strip()
                if not journal:  journal = r2[j_idx] or ""
                if not pub_date: pub_date = r2[d_idx] or ""
                if has_authors:
                    raw = r2[4]
                    if raw:
                        try:
                            authors_raw = json.loads(raw)
                        except Exception:
                            authors_raw = raw

        authors_list = _normalize_authors(authors_raw)
        first_author_last = _first_author_lastname(authors_list)

        if not (title or abstract):
            return jsonify({"error": "no title/abstract available for this pmid"}), 400

        # 4) Generate structured JSON summary
        data = None
        if USE_GEMINI:
            try:
                data = summarise_with_gemini_struct(title, abstract, journal, pub_date, pmid, authors_list, first_author_last)
            except Exception as ge:
                app.logger.warning("Gemini JSON summarisation failed: %s", ge)

        if not data and USE_OPENAI:
            try:
                data = summarise_with_openai(title, abstract, journal, pub_date, pmid)
            except Exception as oe:
                app.logger.warning("OpenAI summarisation failed: %s", oe)

        # 5) Build response prioritising model summary over abstract
        if data:
            takeaway_md = _coerce_md(data.get("takeaway_md"))
            summary_md  = _coerce_md(data.get("summary_md"))

            html = _md_to_html(summary_md) if summary_md else ""
            if not html and takeaway_md:
                html = f"<p>{takeaway_md}</p>"
            if not html:
                first = " ".join((abstract or "").split(". ")[:2]).strip()
                html = f"<p>{first or 'No summary available.'}</p>"
            
            # Cache the generated summary for future use
            try:
                conn_cache = _articles_db()
                conn_cache.execute("""
                    INSERT OR REPLACE INTO summary_cache 
                    (pmid, title, takeaway_md, summary_md, html, journal, pub_date, article_types, authors, created_at, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    pmid, title, takeaway_md, summary_md, html, journal, pub_date,
                    json.dumps(article_types), json.dumps(authors_list), _now(), "model"
                ))
                conn_cache.commit()
                conn_cache.close()
            except Exception as cache_err:
                app.logger.warning("Failed to cache summary for PMID %s: %s", pmid, cache_err)
            
            return jsonify({
                "pmid": pmid,
                "title": title,
                "journal": journal,
                "pub_date": pub_date,
                "article_types": article_types,
                "takeaway_md": takeaway_md,
                "summary_md": summary_md,
                "html": html,
                "source": "model",
                "authors": authors_list
            })

        # 6) Total failure: minimal fallback (abstract snippet only)
        first = " ".join((abstract or "").split(". ")[:2]).strip()
        return jsonify({
            "pmid": pmid,
            "title": title,
            "journal": journal,
            "pub_date": pub_date,
            "article_types": article_types,
            "takeaway_md": "",
            "summary_md": "",
            "html": f"<p>{first or 'No summary available.'}</p>",
            "source": "fallback"
        }), 200

    except Exception as e:
        app.logger.error("SUMMARISE ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": f"summarise failed: {e}"}), 500

# =========================
# Feedback & saved (USERS DB)
# =========================
FEEDBACK_LOG = os.path.join(os.path.dirname(__file__), "feedback.log.jsonl")
def _append_feedback(entry: dict):
    with open(FEEDBACK_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")

@app.route("/feedback", methods=["POST", "OPTIONS"])
def feedback():
    if request.method == "OPTIONS":
        return ("", 204)
    payload = request.get_json(silent=True) or {}
    pmid = str(payload.get("pmid", "")).strip()
    action = str(payload.get("action", "")).strip().lower()
    query  = (payload.get("query") or "").strip()
    if not pmid or action not in ("like", "dislike"):
        return jsonify({"error": "pmid and action ('like'|'dislike') required"}), 400

    user = _get_user()
    ts_iso = _now()

    entry = {
        "ts": int(time.time()),
        "pmid": pmid,
        "action": action,
        "ua": request.headers.get("User-Agent", ""),
        "ip": request.remote_addr,
        "user": user,
        "query": query or None,
    }
    _append_feedback(entry)

    try:
        conn = _users_db()
        with conn:
            conn.execute(
                "INSERT INTO feedback (user, pmid, action, query, ts) VALUES (?,?,?,?,?)",
                (user, pmid, action, query, ts_iso)
            )
            ctx = json.dumps({
                "source": "ui",
                "ua": request.headers.get("User-Agent", ""),
                "ip": request.remote_addr,
                "query": query or None
            })
            conn.execute(
                "INSERT INTO interactions (user, pmid, action, context, ts) VALUES (?,?,?,?,?)",
                (user, pmid, action, ctx, ts_iso)
            )
        conn.close()
    except Exception as e:
        app.logger.warning("FEEDBACK DB write failed: %s", e)

    return jsonify({"ok": True, "saved": entry}), 200

@app.route("/saved", methods=["POST", "OPTIONS"])
def saved_add_min():
    if request.method == "OPTIONS":
        return ("", 204)
    try:
        data = request.get_json(force=True) or {}
        pmid        = (data.get("pmid") or "").strip()
        title       = (data.get("title") or "").strip()
        takeaway_md = (data.get("takeaway_md") or "").strip() or None
        summary_md  = (data.get("summary_md") or "").strip()  or None  # <-- accept & persist summary HTML/MD

        user  = _get_user()
        now   = _now()
        app.logger.warning(f"[SAVE] user={user} pmid={pmid} users_db={USERS_DB_PATH}")

        if not pmid:
            return jsonify({"error": "pmid required"}), 400

        # Fill title from articles metadata if not provided
        if not title:
            md = _fetch_vector_metadata(pmid) or {}
            title = (md.get("title") or md.get("ArticleTitle") or "").strip()

        conn = _users_db()
        with conn:
            # Store whatever we have; None is fine if client didn't send it
            conn.execute(
                "INSERT OR REPLACE INTO saved (user, pmid, title, takeaway_md, summary_md, ts) VALUES (?,?,?,?,?,?)",
                (user, pmid, title, takeaway_md, summary_md, now)
            )
            ctx = json.dumps({"source": "ui", "title": title, "has_summary": bool(summary_md)})
            conn.execute(
                "INSERT INTO interactions (user, pmid, action, context, ts) VALUES (?,?,?,?,?)",
                (user, pmid, "save", ctx, now)
            )
        conn.close()

        return jsonify({"ok": True, "pmid": pmid, "title": title, "stored_summary": bool(summary_md)})
    except Exception as e:
        app.logger.error("SAVED_ADD ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@app.post("/save_summary")
def save_summary():
    try:
        data = request.get_json(force=True) or {}
        pmid = (data.get("pmid") or "").strip()
        takeaway_md = (data.get("takeaway_md") or "").strip()
        summary_md  = (data.get("summary_md") or "").strip()
        if not pmid:
            return jsonify({"error": "pmid required"}), 400
        user = _get_user()

        md = _fetch_vector_metadata(pmid)
        if not md:
            return jsonify({"error": f"pmid {pmid} not found"}), 404
        title = (md.get("title") or "").strip()

        if not (takeaway_md and summary_md):
            journal  = md.get("journal") or ""
            pub_date = md.get("pub_date") or ""
            abstract = (md.get("abstract") or "").strip()
            data2 = None
            if USE_GEMINI:
                try:
                    data2 = summarise_with_gemini_struct(title, abstract, journal, pub_date, pmid)
                except Exception:
                    data2 = None
            if not data2 and USE_OPENAI:
                try:
                    data2 = summarise_with_openai(title, abstract, journal, pub_date, pmid)
                except Exception:
                    data2 = None
            if data2:
                takeaway_md = takeaway_md or (data2.get("takeaway_md") or "").strip()
                summary_md  = summary_md  or (data2.get("summary_md")  or "").strip()

        if not summary_md and not takeaway_md:
            return jsonify({"error": "failed to produce summary to save"}), 502

        conn = _users_db()
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO saved (user, pmid, title, takeaway_md, summary_md, ts) VALUES (?,?,?,?,?,?)",
                (user, pmid, title, takeaway_md, summary_md, _now())
            )
        conn.close()
        return jsonify({"ok": True})
    except Exception as e:
        app.logger.error("SAVE SUMMARY ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@app.get("/saved")
def list_saved():
    try:
        user = _get_user()
        conn = _users_db()
        cur = conn.execute(
            "SELECT pmid, title, takeaway_md, summary_md, ts FROM saved WHERE user=? ORDER BY ts DESC",
            (user,)
        )
        rows = cur.fetchall()
        conn.close()

        items = []
        for r in rows:
            pmid, title, takeaway_md, summary_md, ts = r
            title = (title or "").strip()
            if not title:
                md = _fetch_vector_metadata(pmid) or {}
                title = (md.get("title") or md.get("ArticleTitle") or "").strip()
            items.append({
                "pmid": pmid,
                "title": title,
                "takeaway_md": takeaway_md,
                "summary_md": summary_md,
                "ts": ts
            })
        return jsonify({"user": user, "items": items})
    except Exception as e:
        app.logger.error("LIST SAVED ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@app.delete("/saved/<pmid>")
def delete_saved(pmid):
    try:
        user = _get_user()
        conn = _users_db()
        with conn:
            conn.execute("DELETE FROM saved WHERE user=? AND pmid=?", (user, pmid))
        conn.close()
        return jsonify({"ok": True})
    except Exception as e:
        app.logger.error("DELETE SAVED ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": str(e)}), 500

# =========================
# Pinecone debug
# =========================
@app.get("/debug/pinecone")
def debug_pinecone():
    try:
        pc = Pinecone(api_key=os.environ.get("PINECONE_API_KEY", ""))
        idxs = [i.name for i in pc.list_indexes()]
        info = {"ok": True, "visible_indexes": idxs}
        if PINECONE_INDEX:
            try:
                desc = pc.describe_index(PINECONE_INDEX)
                info["describe_index"] = getattr(desc, "name", str(desc))
            except Exception as de:
                info["describe_error"] = str(de)
        return jsonify(info)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.get("/debug/pmid")
def debug_pmid():
    pmid = (request.args.get("pmid") or "").strip()
    if not pmid:
        return jsonify({"error": "missing pmid"}), 400
    try:
        md = _fetch_vector_metadata(pmid)
        if not md:
            return jsonify({"pmid": pmid, "present": False})
        return jsonify({
            "pmid": pmid,
            "present": True,
            "title_len": len(md.get("title") or ""),
            "abstract_len": len(md.get("abstract") or ""),
            "journal": md.get("journal") or "",
            "pub_date": md.get("pub_date") or "",
            "article_types": md.get("article_types") or [],
        })
    except Exception as e:
        app.logger.error("DEBUG ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": str(e)}), 500

# =========================
# Bootstrap (ensure USERS DB schema and ARTICLES FTS)
# =========================
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", 5000)))
    parser.add_argument("--host", type=str, default=os.getenv("HOST", "127.0.0.1"))
    args = parser.parse_args()

    print(f"[BOOT] Using index: {PINECONE_INDEX} on {args.host}:{args.port}")
    print(f"[BOOT] ARTICLES_DB={ARTICLES_DB_PATH} | USERS_DB={USERS_DB_PATH}")

    # Ensure USERS DB tables exist
    conn_u = _users_db()
    conn_u.close()

    # Ensure FTS5 exists in ARTICLES DB (best-effort)
    try:
        conn_a = _articles_db()

        # Create FTS (content-linked to articles)
        conn_a.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts
            USING fts5(
              title, 
              abstract,
              content='articles',
              content_rowid='rowid'
            );
        """)

        # Keep FTS in sync with articles
        conn_a.executescript("""
        CREATE TRIGGER IF NOT EXISTS articles_ai AFTER INSERT ON articles BEGIN
          INSERT INTO articles_fts(rowid, title, abstract)
          VALUES (new.rowid, new.title, new.abstract);
        END;
        CREATE TRIGGER IF NOT EXISTS articles_ad AFTER DELETE ON articles BEGIN
          INSERT INTO articles_fts(articles_fts, rowid, title, abstract)
          VALUES ('delete', old.rowid, old.title, old.abstract);
        END;
        CREATE TRIGGER IF NOT EXISTS articles_au AFTER UPDATE ON articles BEGIN
          INSERT INTO articles_fts(articles_fts, rowid, title, abstract)
          VALUES ('delete', old.rowid, old.title, old.abstract);
          INSERT INTO articles_fts(rowid, title, abstract)
          VALUES (new.rowid, new.title, new.abstract);
        END;
        """)

        # Backfill if empty
        n = conn_a.execute("SELECT COUNT(*) FROM articles_fts").fetchone()[0]
        if n == 0:
            conn_a.execute("""
                INSERT INTO articles_fts(rowid, title, abstract)
                SELECT rowid, title, abstract FROM articles
            """)
            conn_a.commit()
            print("[FTS] Re-populated articles_fts from articles.")
    except Exception as e:
        print(f"[FTS] Init/check failed: {e}")
    finally:
        try:
            conn_a.close()
        except Exception:
            pass

    app.run(host=args.host, port=args.port, debug=True)