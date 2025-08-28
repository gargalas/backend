#!/usr/bin/env python3
import argparse
import sqlite3
import json
from math import log
from datetime import datetime, UTC

# -----------------------
# CLI
# -----------------------
parser = argparse.ArgumentParser(description="Explain concept scoring for articles.")
parser.add_argument("--db", default="user_data.db", help="Path to SQLite database")
parser.add_argument("--limit", type=int, default=10, help="Max number of articles to process")
parser.add_argument("--interests", help="Comma-separated list of interest slugs to boost (match concept exactly)")
parser.add_argument("--max-concepts", type=int, default=15, help="Print up to N top concepts per article")
parser.add_argument("--pmid", help="Only process a specific PMID")
parser.add_argument("--where", help='Optional SQL WHERE clause for filtering, e.g. "journal LIKE \'%Radiology%\'"')
parser.add_argument("--no-idf", action="store_true", help="Disable IDF scaling")
parser.add_argument("--generic-mesh-scale", type=float, default=0.15, help="Downscale generic MeSH concepts")
parser.add_argument("--type-weights", default='{"mesh":0.35,"device":0.9,"procedure":0.8,"topic":1.0}',
                    help='JSON for type weights, e.g. \'{"mesh":0.35,"device":0.9,"procedure":0.8,"topic":1.0}\'')
parser.add_argument("--interest-boost", type=float, default=1.3, help="Multiplier if concept is in interests")
args = parser.parse_args()

TYPE_WEIGHTS = json.loads(args.type_weights)

# These are “generic” MeSH that we don’t want dominating scores
GENERIC_MESH = {
    "humans","male","female","adult","aged","young-adult","middle-aged",
    "animals","mice","double-blind-method","placebo","healthy-volunteers"
}

def concept_type(slug: str) -> str:
    """Infer type by prefix used in your pipeline: mesh:, device:, procedure:, topic: (default topic)."""
    if slug.startswith("mesh:"): return "mesh"
    if slug.startswith("device:"): return "device"
    if slug.startswith("procedure:"): return "procedure"
    return "topic"

def is_generic_mesh(slug: str) -> bool:
    if not slug.startswith("mesh:"): return False
    return slug.split(":", 1)[1] in GENERIC_MESH

def load_articles(conn: sqlite3.Connection, limit: int, pmid: str | None, where: str | None):
    where_clause = ""
    params: list = []
    if pmid:
        where_clause = "WHERE pmid = ?"
        params = [pmid]
    elif where:
        where_clause = f"WHERE {where}"
    sql = f"""
        SELECT pmid, title, journal, pub_date
        FROM articles
        {where_clause}
        ORDER BY pub_date DESC
        LIMIT ?
    """
    params.append(limit)
    cur = conn.execute(sql, params)
    return cur.fetchall()

def load_concepts_for(conn: sqlite3.Connection, pmid: str):
    cur = conn.execute(
        "SELECT concept, weight FROM article_concepts WHERE pmid=? ORDER BY weight DESC",
        (pmid,)
    )
    return cur.fetchall()  # list of (concept, weight)

def build_idf_cache(conn: sqlite3.Connection):
    """
    IDF ~ log((N+1)/(df+1)), squashed to [0.3, 1.0].
    N = number of articles; df = number of docs a concept appears in.
    """
    cache: dict[str, float] = {}
    # total docs
    N = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0] or 1
    # doc freq per concept
    for c, df in conn.execute("""
        SELECT concept, COUNT(*) AS df
        FROM (SELECT concept, pmid FROM article_concepts GROUP BY concept, pmid)
        GROUP BY concept
    """):
        # smooth + clamp
        val = log((N + 1) / (df + 1))
        cache[c] = max(0.3, min(1.0, val))
    return cache

def normalize_interests(s: str | None):
    if not s: return set()
    return {x.strip().lower() for x in s.split(",") if x.strip()}

def now_iso():
    return datetime.now(UTC).isoformat(timespec="seconds")

def main():
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    idf_cache = {} if args.no_idf else build_idf_cache(conn)
    interests = normalize_interests(args.interests)

    rows = load_articles(conn, args.limit, args.pmid, args.where)
    if not rows:
        print("No matching articles found.")
        return

    print(f"# Concept QA Report @ {now_iso()}\n")
    print("Type weights:", TYPE_WEIGHTS, "; generic_mesh×", args.generic_mesh_scale,
          "; idf=", ("on" if not args.no_idf else "off"), f"; interest_boost×{args.interest_boost}")
    print()

    for r in rows:
        pmid = r["pmid"]
        title = r["title"] or ""
        journal = r["journal"] or ""
        pub_date = r["pub_date"] or ""

        # load concepts for this article
        concept_rows = load_concepts_for(conn, pmid)

        # compute scores
        explained = []
        total_score = 0.0
        for slug, w in concept_rows:
            ctype = concept_type(slug)
            tscale = TYPE_WEIGHTS.get(ctype, 1.0)
            gscale = args.generic_mesh_scale if is_generic_mesh(slug) else 1.0
            idf = (idf_cache.get(slug, 1.0) if not args.no_idf else 1.0)
            boost = args.interest_boost if (slug in interests) else 1.0

            score = float(w) * tscale * gscale * idf * boost
            total_score += score
            explained.append({
                "slug": slug,
                "weight": float(w),
                "type": ctype,
                "type_scale": tscale,
                "generic_mesh_scale": gscale,
                "idf": idf,
                "interest_boost": (args.interest_boost if slug in interests else 1.0),
                "score": score
            })

        explained.sort(key=lambda x: x["score"], reverse=True)

        # print block
        print(f"PMID: {pmid}")
        print(f"Title: {title}")
        print(f"Journal/Date: {journal} | {pub_date}")
        print(f"Total concept score: {total_score:.3f}")
        print("Top concepts:")
        for e in explained[:args.max_concepts]:
            print(f"  - {e['slug']:40s} "
                  f"w={e['weight']:.3f} ×type={e['type_scale']:.2f} "
                  f"×generic={e['generic_mesh_scale']:.2f} ×idf={e['idf']:.2f} "
                  f"×boost={e['interest_boost']:.2f}  → score={e['score']:.3f}")
        print()

    conn.close()

if __name__ == "__main__":
    main()