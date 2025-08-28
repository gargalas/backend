#!/usr/bin/env python3
import os
import json
import sqlite3
import argparse
import re
from pathlib import Path
from typing import Dict, Iterable, Tuple

# -------- load user-editable keyword catalog --------
# You can edit weights, keywords, and concept types in concepts_catalog.py
from concepts_catalog import (
    DEVICE_KEYWORDS,
    PROCEDURE_KEYWORDS,
    TOPIC_KEYWORDS,
    DEFAULT_WEIGHTS,
)

DB_PATH_DEFAULT = "articles.db"
BATCH_COMMIT = 500


def slugify(s: str) -> str:
    s = s.strip().lower()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"-{2,}", "-", s)
    return s


def open_db(path: str) -> sqlite3.Connection:
    if not Path(path).exists():
        raise SystemExit(f"[FATAL] DB not found: {path}")
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def ensure_tables(conn: sqlite3.Connection) -> None:
    # These match your existing schema; no destructive changes.
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS concepts (
          concept_id TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          type TEXT NOT NULL -- 'mesh','device','procedure','topic'
        );

        CREATE TABLE IF NOT EXISTS article_concepts (
          pmid TEXT NOT NULL,
          concept TEXT NOT NULL,
          weight REAL,
          PRIMARY KEY (pmid, concept)
        );
        """
    )
    conn.commit()


def upsert_concept(conn: sqlite3.Connection, name: str, ctype: str) -> str:
    cid = slugify(name)
    conn.execute(
        """
        INSERT INTO concepts (concept_id, name, type)
        VALUES (?, ?, ?)
        ON CONFLICT(concept_id) DO UPDATE SET
          name=excluded.name,
          type=excluded.type
        """,
        (cid, name, ctype),
    )
    return cid


def link_article_concept(conn: sqlite3.Connection, pmid: str, cid: str, weight: float) -> None:
    # Keep the higher weight if we see the pair again
    cur = conn.execute(
        "SELECT weight FROM article_concepts WHERE pmid=? AND concept=?",
        (pmid, cid),
    )
    row = cur.fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO article_concepts (pmid, concept, weight) VALUES (?,?,?)",
            (pmid, cid, float(weight)),
        )
    else:
        if float(weight) > float(row[0] or 0.0):
            conn.execute(
                "UPDATE article_concepts SET weight=? WHERE pmid=? AND concept=?",
                (float(weight), pmid, cid),
            )


def parse_mesh(mesh_json: str) -> Iterable[str]:
    if not mesh_json:
        return []
    try:
        arr = json.loads(mesh_json)
        # arr can be ["Term1","Term2"] or [{"term":"Term1"}, ...] depending on your loader
        out = []
        for x in arr:
            if isinstance(x, str):
                out.append(x)
            elif isinstance(x, dict):
                # try common fields
                out.append(x.get("term") or x.get("name") or x.get("descriptor") or "")
        return [t for t in out if t]
    except Exception:
        return []


def scan_keywords(text: str, catalog: Dict[str, Iterable[str]]) -> Iterable[Tuple[str, str]]:
    """
    Yields (keyword, normalized) for each match in text.
    Uses word-boundary case-insensitive contains for safety.
    """
    t = f" {text.lower()} "  # pad so \b works at ends
    for display_name, variants in catalog.items():
        for v in variants:
            pat = r"\b" + re.escape(v.lower()) + r"\b"
            if re.search(pat, t):
                yield display_name, v
                break  # only need the first variant hit per display_name


def process_article_row(
    conn: sqlite3.Connection,
    row: Tuple[str, str, str, str],  # pmid, title, abstract, mesh_json
    weights=DEFAULT_WEIGHTS,
) -> int:
    pmid, title, abstract, mesh_json = row
    title = title or ""
    abstract = abstract or ""
    text = (title + " " + abstract).strip().lower()

    added = 0

    # 1) MeSH terms (highest confidence)
    for mesh in parse_mesh(mesh_json):
        cid = upsert_concept(conn, mesh, "mesh")
        link_article_concept(conn, pmid, cid, weights.get("mesh", 1.0))
        added += 1

    # 2) Devices
    for disp, _hit in scan_keywords(text, DEVICE_KEYWORDS):
        cid = upsert_concept(conn, disp, "device")
        link_article_concept(conn, pmid, cid, weights.get("device", 0.6))
        added += 1

    # 3) Procedures
    for disp, _hit in scan_keywords(text, PROCEDURE_KEYWORDS):
        cid = upsert_concept(conn, disp, "procedure")
        link_article_concept(conn, pmid, cid, weights.get("procedure", 0.6))
        added += 1

    # 4) Topics
    for disp, _hit in scan_keywords(text, TOPIC_KEYWORDS):
        cid = upsert_concept(conn, disp, "topic")
        link_article_concept(conn, pmid, cid, weights.get("topic", 0.5))
        added += 1

    return added


def main():
    ap = argparse.ArgumentParser(description="Populate concepts & article_concepts from article text.")
    ap.add_argument("--db", default=DB_PATH_DEFAULT, help="Path to SQLite DB (default: articles.db)")
    ap.add_argument("--limit", type=int, default=0, help="Process only N rows (0 = all)")
    ap.add_argument("--commit-every", type=int, default=BATCH_COMMIT, help=f"Commit every N rows (default {BATCH_COMMIT})")
    args = ap.parse_args()

    conn = open_db(args.db)
    ensure_tables(conn)

    # Only process articles with non-empty abstract (fastest ROI)
    sql = """
      SELECT pmid, title, abstract, mesh_terms
      FROM articles
      WHERE abstract IS NOT NULL AND length(trim(abstract)) > 0
    """
    if args.limit and args.limit > 0:
        sql += " LIMIT ?"

    cur = conn.execute(sql, (args.limit,) if args.limit else ())
    rows = cur.fetchall()
    total = len(rows)
    print(f"[INFO] Loaded {total} article rows from {args.db}")

    added_links = 0
    for i, row in enumerate(rows, start=1):
        added_links += process_article_row(conn, row)
        if i % args.commit_every == 0:
            conn.commit()
            print(f"[INFO] Processed {i}/{total} …")

    conn.commit()

    # Final counts
    c1 = conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0]
    c2 = conn.execute("SELECT COUNT(*) FROM article_concepts").fetchone()[0]
    conn.close()

    print(f"[DONE] concepts={c1} article_concepts={c2} (links_added_this_run≈{added_links})")


if __name__ == "__main__":
    main()