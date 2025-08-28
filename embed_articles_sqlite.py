#!/usr/bin/env python3
import os
import sys
import time
import math
import sqlite3
import argparse
import itertools
from typing import List, Dict, Tuple, Optional

# --- .env support ---
try:
    from dotenv import load_dotenv, find_dotenv
    p = find_dotenv()
    if p:
        load_dotenv(p, override=False)
except Exception:
    pass

# --- 3P libs (pip install google-generativeai pinecone-client) ---
import google.generativeai as genai
from pinecone import Pinecone, exceptions as pc_ex

# ------------------------------
# Helpers
# ------------------------------
def chunked(seq, n):
    it = iter(seq)
    while True:
        batch = list(itertools.islice(it, n))
        if not batch: break
        yield batch

def now_iso():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def ensure_pinecone(index_name: str):
    api_key = os.environ.get("PINECONE_API_KEY", "")
    if not api_key:
        raise RuntimeError("PINECONE_API_KEY missing (set in environment or .env).")
    pc = Pinecone(api_key=api_key)
    # This call will 401 if key invalid / 404 if index missing.
    idx = pc.Index(index_name)
    return idx

def init_gemini():
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        raise RuntimeError("GEMINI_API_KEY missing (set in environment or .env).")
    genai.configure(api_key=key)

def fetch_rows(conn: sqlite3.Connection, where: Optional[str], limit: Optional[int], resume: bool) -> List[Tuple]:
    cur = conn.cursor()
    base = """
      SELECT pmid, COALESCE(title,''), COALESCE(abstract,''), 
             COALESCE(journal,''), COALESCE(pub_date,''), 
             COALESCE(article_types,''), COALESCE(mesh_terms,'')
      FROM articles
    """
    clauses = []
    if where:
        clauses.append(f"({where})")
    if clauses:
        base += " WHERE " + " AND ".join(clauses)
    base += " ORDER BY pmid"
    if limit:
        base += f" LIMIT {int(limit)}"
    rows = cur.execute(base).fetchall()
    return rows

def pinecone_fetch_existing(index, ids: List[str], namespace: str) -> Dict[str, bool]:
    # Pinecone v5 "fetch" supports up to 1000 ids per call
    existing = {}
    for batch in chunked(ids, 1000):
        try:
            resp = index.fetch(ids=batch, namespace=namespace)
            vectors = getattr(resp, "vectors", None)
            if vectors is None and hasattr(resp, "to_dict"):
                vectors = resp.to_dict().get("vectors", {})
            for vid in (vectors or {}):
                existing[vid] = True
        except Exception:
            # if fetch fails, just assume none exist (fail-open)
            pass
    return existing

def batch_embed_gemini(model: str, texts: List[str]) -> List[List[float]]:
    # We call single-by-single (Gemini embeddings are fast enough & avoids per-request size pitfalls)
    out = []
    for t in texts:
        resp = genai.embed_content(model=model, content=t)
        emb = resp.get("embedding")
        if not emb or not isinstance(emb, list):
            raise RuntimeError("Gemini returned no embedding.")
        out.append(emb)
    return out

# ------------------------------
# Main
# ------------------------------
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, help="SQLite DB path (articles table expected).")
    parser.add_argument("--index", required=True, help="Pinecone index name.")
    parser.add_argument("--provider", choices=["gemini"], default="gemini")
    parser.add_argument("--model", default="text-embedding-004")
    parser.add_argument("--dim", type=int, default=768)
    parser.add_argument("--batch", type=int, default=64, help="How many texts to embed per batch (iterative single calls inside).")
    parser.add_argument("--upsert-batch", type=int, default=64, help="How many vectors to upsert in one Pinecone call.")
    parser.add_argument("--rate-per-sec", type=float, default=6.0, help="Soft rate limiter for embedding requests.")
    parser.add_argument("--where", type=str, default=None, help="SQL WHERE clause to filter rows (no 'WHERE' keyword).")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of rows from SQLite.")
    parser.add_argument("--resume", action="store_true", help="Skip rows that already exist in Pinecone (namespace-aware).")
    parser.add_argument("--check-pinecone", action="store_true", help="Dry-run Pinecone connectivity and exit.")
    parser.add_argument("--skip-existing", action="store_true", help="Alias for --resume.")
    parser.add_argument("--namespace", type=str, default="", help="Pinecone namespace to upsert into (default empty namespace).")
    parser.add_argument("--also-default", action="store_true", help="Mirror upserts into the default namespace ('') in addition to --namespace.")
    parser.add_argument("--tag", type=str, default=None, help="Optional metadata tag (e.g., 'batch:2025-08-10').")

    args = parser.parse_args()
    if args.skip_existing:
        args.resume = True

    # Pinecone connectivity
    try:
        index = ensure_pinecone(args.index)
    except pc_ex.UnauthorizedException as e:
        print("[FATAL] Pinecone Unauthorized - check PINECONE_API_KEY.", file=sys.stderr)
        raise
    except Exception:
        raise

    if args.check_pinecone:
        print("[OK] Pinecone reachable and index exists.")
        return

    # Gemini init
    if args.provider == "gemini":
        init_gemini()

    # SQLite
    conn = sqlite3.connect(args.db)
    rows = fetch_rows(conn, args.where, args.limit, resume=args.resume)
    print(f"[INFO] Loaded {len(rows)} rows from SQLite"
          + (f" with where='{args.where}'" if args.where else "")
          + (f" (resume enabled)" if args.resume else "")
          + f". Namespace='{args.namespace or '<default>'}'")

    if not rows:
        print("[DONE] Nothing to embed.")
        return

    # Optionally pre-check existing
    existing = {}
    if args.resume:
        ids = [r[0] for r in rows]
        print("[INFO] Checking existing vectors in Pinecone to skip re-embeds…")
        existing = pinecone_fetch_existing(index, ids, namespace=args.namespace)
        print(f"[INFO] {len(existing)} already present in namespace '{args.namespace or '<default>'}'.")

    # Prepare texts & metadata
    def make_text(title: str, abstract: str, journal: str, date: str) -> str:
        # Keep it compact, focus on title + abstract for embedding
        parts = [title.strip()]
        if abstract and abstract.strip():
            parts.append(abstract.strip())
        # Journal/date can help a bit, but avoid exploding the token length
        if journal: parts.append(f"Journal: {journal.strip()}")
        if date:    parts.append(f"Date: {date.strip()}")
        return "\n\n".join(parts)

    def meta_dict(pmid, title, journal, pub_date, types_json, mesh_json) -> Dict:
        # store usable metadata for retrieval
        import json
        try:
            article_types = json.loads(types_json) if types_json else []
        except Exception:
            article_types = []
        try:
            mesh_terms = json.loads(mesh_json) if mesh_json else []
        except Exception:
            mesh_terms = []
        md = {
            "pmid": pmid,
            "title": title,
            "journal": journal,
            "pub_date": pub_date,
            "article_types": article_types,
            "mesh_terms": mesh_terms,
            "ingested_at": now_iso(),
        }
        if args.tag:
            md["tag"] = args.tag
        return md

    # Loop: embed & upsert
    total = 0
    rate_spacing = 1.0 / max(args.rate_per_sec, 0.001)  # seconds between single embed calls
    to_upsert: List[Tuple[str, List[float], Dict]] = []

    try:
        for batch in chunked(rows, args.batch):
            # Build embedding input for *new* IDs if resuming
            ids, titles, texts, md = [], [], [], []
            for (pmid, title, abstract, journal, pub_date, types_json, mesh_json) in batch:
                if args.resume and existing.get(pmid):
                    continue
                ids.append(pmid)
                titles.append(title)
                texts.append(make_text(title, abstract, journal, pub_date))
                md.append(meta_dict(pmid, title, journal, pub_date, types_json, mesh_json))

            if not ids:
                continue

            # Embed one by one to stay within model/content constraints & rate-limit
            vecs: List[List[float]] = []
            t0 = time.time()
            for i, t in enumerate(texts):
                if i > 0:
                    # rate limit between single calls
                    dt = time.time() - t0
                    sleep_needed = max(0.0, rate_spacing - dt)
                    if sleep_needed > 0:
                        time.sleep(sleep_needed)
                t0 = time.time()
                v = genai.embed_content(model=args.model, content=t).get("embedding")
                if not v or len(v) != args.dim:
                    raise RuntimeError(f"Bad embedding dim: got {len(v) if v else 'None'}, expected {args.dim}")
                vecs.append(v)

            for i, pmid in enumerate(ids):
                to_upsert.append((pmid, vecs[i], md[i]))

            # Upsert in configured chunks
            for up in chunked(to_upsert, args.upsert_batch):
                # default or custom namespace
                vectors = [{"id": pid, "values": vec, "metadata": m} for (pid, vec, m) in up]
                index.upsert(vectors=vectors, namespace=args.namespace)
                if args.also_default and args.namespace != "":
                    # mirror into default namespace too
                    index.upsert(vectors=vectors, namespace="")
                total += len(up)

                # clear staged
                to_upsert = to_upsert[len(up):]

                # progress
                print(f"[INFO] Upserted {total}/{len(rows)} …")

        # flush any remainder
        if to_upsert:
            vectors = [{"id": pid, "values": vec, "metadata": m} for (pid, vec, m) in to_upsert]
            index.upsert(vectors=vectors, namespace=args.namespace)
            if args.also_default and args.namespace != "":
                index.upsert(vectors=vectors, namespace="")
            total += len(to_upsert)
            print(f"[INFO] Upserted {total}/{len(rows)} …")

        print(f"[DONE] Upserted {total}/{len(rows)} to Pinecone (namespace='{args.namespace or '<default>'}')"
              + (" and mirrored to <default>" if args.also_default and args.namespace != "" else ""))
    finally:
        conn.close()

if __name__ == "__main__":
    main()