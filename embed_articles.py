#!/usr/bin/env python3
import os
import json
import time
import sqlite3
from typing import List, Dict, Any, Tuple

from dotenv import load_dotenv
import google.generativeai as genai
from pinecone import Pinecone, ServerlessSpec

# ========== ENV / CONFIG ==========
load_dotenv()

DB_PATH           = os.getenv("DB_PATH", "articles.db")  # <-- your SQLite file
GEMINI_API_KEY    = os.getenv("GEMINI_API_KEY")
PINECONE_API_KEY  = os.getenv("PINECONE_API_KEY")
PINECONE_INDEX    = os.getenv("PINECONE_INDEX", "radiology-articles-768")  # keep name consistent
PINECONE_CLOUD    = os.getenv("PINECONE_CLOUD", "aws")
PINECONE_REGION   = os.getenv("PINECONE_REGION", "us-east-1")

# IMPORTANT: gemini-embedding-001 is 768-dim  
EMBED_MODEL       = os.getenv("EMBED_MODEL", "models/embedding-001")
EMBED_DIM         = int(os.getenv("EMBED_DIM", "768"))

BATCH_SIZE        = int(os.getenv("BATCH_SIZE", "100"))
# Truncate long abstracts to keep latency/cost reasonable; you can raise this safely
MAX_TEXT_CHARS    = int(os.getenv("MAX_TEXT_CHARS", "16000"))

if not GEMINI_API_KEY:
    raise SystemExit("Set GEMINI_API_KEY in your environment/.env")
if not PINECONE_API_KEY:
    raise SystemExit("Set PINECONE_API_KEY in your environment/.env")

# ========== CLIENTS ==========
genai.configure(api_key=GEMINI_API_KEY)
pc = Pinecone(api_key=PINECONE_API_KEY)

# List index names robustly across SDK versions
def _list_index_names(client: Pinecone) -> List[str]:
    names: List[str] = []
    try:
        for ix in client.list_indexes():
            name = getattr(ix, "name", None) or (ix.get("name") if isinstance(ix, dict) else None)
            if name:
                names.append(name)
    except Exception:
        # fallback for very old clients returning dict
        try:
            items = client.list_indexes() or []
            for ix in items:
                if isinstance(ix, dict) and "name" in ix:
                    names.append(ix["name"])
        except Exception:
            pass
    return names

if PINECONE_INDEX not in _list_index_names(pc):
    print(f"[INFO] Creating Pinecone index '{PINECONE_INDEX}' ({EMBED_DIM}d, cosine) in {PINECONE_CLOUD}/{PINECONE_REGION}…")
    pc.create_index(
        name=PINECONE_INDEX,
        dimension=EMBED_DIM,
        metric="cosine",
        spec=ServerlessSpec(cloud=PINECONE_CLOUD, region=PINECONE_REGION),
    )

index = pc.Index(PINECONE_INDEX)

# ========== DB HELPERS ==========
def _table_has_column(conn: sqlite3.Connection, table: str, col: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any((r[1] or "").lower() == col.lower() for r in rows)

def _load_articles(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """
    Pull pmid, title, authors, abstract, journal, pub_date, article_types, mesh_terms.
    Also tries to collect keywords (from articles.keywords or article_keywords table)
    and concepts (from article_concepts table).
    """
    # Base columns — all optional except pmid and title or abstract
    colset = set(c.lower() for c, in conn.execute("SELECT name FROM pragma_table_info('articles')"))
    sel_cols = ["pmid", "title", "abstract", "journal", "pub_date", "article_types", "mesh_terms", "authors"]
    # Only select columns that exist
    present = [c for c in sel_cols if c.lower() in colset]
    sql = "SELECT " + ", ".join(present) + " FROM articles"
    rows = conn.execute(sql).fetchall()

    # Column indices
    idx = {c.lower(): i for i, c in enumerate(present)}

    # Optional keywords table or column
    has_kw_col = _table_has_column(conn, "articles", "keywords")
    has_kw_tbl = bool(conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='article_keywords'"
    ).fetchone())

    # Load keywords map if table exists
    kw_map: Dict[str, List[str]] = {}
    if has_kw_tbl:
        for pmid, kw in conn.execute("SELECT pmid, keyword FROM article_keywords"):
            pmid = str(pmid)
            kw_map.setdefault(pmid, []).append((kw or "").strip())

    # Load concepts map if table exists (usual schema: article_concepts(pmid, concept, weight?))
    concepts_map: Dict[str, List[str]] = {}
    if conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='article_concepts'"
    ).fetchone():
        for pmid, concept in conn.execute("SELECT pmid, concept FROM article_concepts"):
            pmid = str(pmid)
            concepts_map.setdefault(pmid, []).append((concept or "").strip())

    out: List[Dict[str, Any]] = []
    for row in rows:
        def get(c: str):
            i = idx.get(c)
            return row[i] if i is not None else None

        pmid = str(get("pmid") or "").strip()
        title = (get("title") or "").strip()
        abstract = (get("abstract") or "").strip()
        journal = (get("journal") or "").strip()
        pub_date = (get("pub_date") or "").strip()

        # JSON columns may be stored as JSON-text
        def _maybe_json_list(v) -> List[str]:
            if not v:
                return []
            if isinstance(v, list):
                return [str(x).strip() for x in v if str(x).strip()]
            s = str(v)
            try:
                arr = json.loads(s)
                if isinstance(arr, list):
                    return [str(x).strip() for x in arr if str(x).strip()]
            except Exception:
                pass
            # fallback: split by semicolons/commas
            parts = [p.strip() for p in s.replace(";", ",").split(",")]
            return [p for p in parts if p]

        article_types = _maybe_json_list(get("article_types"))
        mesh_terms    = _maybe_json_list(get("mesh_terms"))
        authors       = _maybe_json_list(get("authors"))

        # Keywords precedence: column > table map
        keywords: List[str] = []
        if has_kw_col and _table_has_column(conn, "articles", "keywords"):
            keywords = _maybe_json_list(get("keywords"))
        if not keywords and pmid in kw_map:
            keywords = [k for k in kw_map.get(pmid, []) if k]

        concepts = [c for c in concepts_map.get(pmid, []) if c]

        out.append({
            "pmid": pmid,
            "title": title,
            "abstract": abstract,
            "journal": journal,
            "pub_date": pub_date,
            "article_types": article_types,
            "mesh_terms": mesh_terms,
            "authors": authors,
            "keywords": keywords,
            "concepts": concepts,
        })
    return out

# ========== EMBEDDING ==========
def embed_with_retry(text: str, retries: int = 5, base_delay: float = 1.0) -> List[float]:
    last_err = None
    for attempt in range(retries):
        try:
            res = genai.embed_content(
                model=EMBED_MODEL,
                content=text,
                task_type="SEMANTIC_SIMILARITY"
            )
            # Gemini returns {"embedding": [...]} for embedding-001
            emb = res.get("embedding") if isinstance(res, dict) else getattr(res, "embedding", None)
            if not emb:
                raise RuntimeError("No embedding returned from Gemini")
            # sanity check on dim
            if len(emb) != EMBED_DIM:
                raise RuntimeError(f"Embedding dim {len(emb)} != expected {EMBED_DIM}")
            return emb
        except Exception as e:
            last_err = e
            sleep_s = base_delay * (2 ** attempt)
            print(f"[WARN] Embed failed (attempt {attempt+1}/{retries}): {e}. Sleeping {sleep_s:.1f}s")
            time.sleep(sleep_s)
    raise RuntimeError(f"Embedding failed after {retries} retries: {last_err}")

def build_text_for_embedding(rec: Dict[str, Any]) -> str:
    """
    Compose the text used for the embedding.
    We keep it focused on Title + Abstract, with light tails for recall.
    """
    parts: List[str] = []
    title = (rec.get("title") or "").strip()
    abstract = (rec.get("abstract") or "").strip()

    if title:
        parts.append(title)
    if abstract:
        parts.append(abstract)

    # Append light signals (kept short so they don't drown the abstract)
    tail: List[str] = []

    kws = [k for k in (rec.get("keywords") or []) if k]
    if kws:
        tail.append("Keywords: " + ", ".join(kws[:10]))

    mesh = [m for m in (rec.get("mesh_terms") or []) if m]
    if mesh:
        tail.append("MeSH: " + ", ".join(mesh[:12]))

    conc = [c for c in (rec.get("concepts") or []) if c]
    if conc:
        tail.append("Concepts: " + ", ".join(conc[:12]))

    if tail:
        parts.append("\n".join(tail))

    text = "\n\n".join(parts).strip()

    # Truncate (advice): 16k chars is usually enough for PubMed abstracts and keeps latency tight.
    # You can increase to 20000 safely if your abstracts are very long.
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
    return text

def build_vector(rec: Dict[str, Any]) -> Dict[str, Any]:
    pmid = rec.get("pmid") or ""
    if not pmid:
        raise ValueError("Missing pmid")
    if not ((rec.get("title") or "").strip() or (rec.get("abstract") or "").strip()):
        raise ValueError("Missing both title and abstract")

    text = build_text_for_embedding(rec)
    values = embed_with_retry(text)

    metadata = {
        "pmid": pmid,
        "title": rec.get("title") or "",
        "abstract": rec.get("abstract") or "",
        "journal": rec.get("journal") or "",
        "pub_date": rec.get("pub_date") or "",
        "article_types": rec.get("article_types") or [],
        "mesh_terms": rec.get("mesh_terms") or [],
        "authors": rec.get("authors") or [],
        "keywords": rec.get("keywords") or [],
        "concepts": rec.get("concepts") or [],
    }
    return {"id": pmid, "values": values, "metadata": metadata}

def upsert_batch(vectors: List[Dict[str, Any]]):
    if not vectors:
        return
    index.upsert(vectors=vectors)

# ========== MAIN ==========
def main():
    conn = sqlite3.connect(DB_PATH)
    try:
        articles = _load_articles(conn)
    finally:
        conn.close()

    total = len(articles)
    print(f"[INFO] Loaded {total} rows from {DB_PATH}.")

    batch: List[Dict[str, Any]] = []
    upserts = 0
    skipped = 0
    for i, rec in enumerate(articles, 1):
        try:
            vec = build_vector(rec)
            batch.append(vec)
            if len(batch) >= BATCH_SIZE:
                upsert_batch(batch)
                upserts += len(batch)
                print(f"[INFO] Upserted {upserts}/{total} vectors…")
                batch.clear()
        except Exception as e:
            skipped += 1
            print(f"[WARN] Skipping PMID {rec.get('pmid')}: {e}")

    if batch:
        upsert_batch(batch)
        upserts += len(batch)
        print(f"[INFO] Upserted {upserts}/{total} vectors (final batch).")

    print(f"[DONE] Upserted: {upserts}, Skipped: {skipped}, Total: {total}")

if __name__ == "__main__":
    main()