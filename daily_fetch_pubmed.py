#!/usr/bin/env python3
"""
Daily PubMed fetcher: walks day-by-day (newest -> older) for N months and
downloads up to 10,000 abstracts per day into SQLite.

Usage examples:
  # Default: end today, go back 3 months, cap 10k/day
  python daily_fetch_pubmed.py

  # Explicit end date and months, custom DB path
  python daily_fetch_pubmed.py --end 2025-08-19 --months 3 --db articles.db

  # Re-run a specific period and overwrite log for those days
  python daily_fetch_pubmed.py --start 2025-07-01 --end 2025-07-31 --force
"""
import os
import sqlite3
import time
import requests
import json
import argparse
from datetime import datetime, timedelta, timezone, date
from typing import List, Tuple, Optional
from xml.etree import ElementTree as ET

# -----------------------
# Defaults
# -----------------------
CHUNK = 200
MAX_PER_DAY_DEFAULT = 10_000
DB_PATH_DEFAULT = "articles.db"
NCBI_API_KEY = os.getenv("NCBI_API_KEY")  # optional but recommended

ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH_URL  = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
HEADERS = {"User-Agent": "brevmd-pubmed-daily/1.0 (+contact: you@example.com)"}

# -----------------------
# DB schema
# -----------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
  pmid TEXT PRIMARY KEY,
  title TEXT,
  authors TEXT,         -- JSON array of strings (first up to 10)
  abstract TEXT,
  journal TEXT,
  pub_date TEXT,
  article_types TEXT,   -- JSON array
  mesh_terms TEXT,      -- JSON array
  has_refs INTEGER,     -- 0/1
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS article_citations (
  pmid TEXT NOT NULL,
  cited_pmid TEXT NOT NULL,
  source TEXT,
  PRIMARY KEY (pmid, cited_pmid)
);
CREATE TABLE IF NOT EXISTS fetch_log (
  day TEXT PRIMARY KEY,         -- YYYY-MM-DD
  found INTEGER NOT NULL,       -- total PubMed says exist for that day
  stored INTEGER NOT NULL,      -- actually stored (capped by --max-per-day)
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  notes TEXT
);
"""

# -----------------------
# Helpers
# -----------------------
def utc_iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def ensure_schema(conn: sqlite3.Connection):
    conn.executescript(SCHEMA)

def text_or_none(node: Optional[ET.Element]) -> str:
    if node is None:
        return ""
    return "".join(node.itertext()).strip()

def parse_pub_date(cit: ET.Element) -> str:
    date_node = cit.find(".//Journal/JournalIssue/PubDate")
    if date_node is not None:
        parts = [text_or_none(date_node.find("Year")),
                 text_or_none(date_node.find("Month")),
                 text_or_none(date_node.find("Day"))]
        return " ".join([p for p in parts if p]).strip()
    return ""

def first_n_authors(cit: ET.Element, n: int = 10) -> List[str]:
    out: List[str] = []
    for a in cit.findall(".//AuthorList/Author"):
        last = text_or_none(a.find("LastName"))
        fore = text_or_none(a.find("ForeName")) or text_or_none(a.find("Initials"))
        name = (f"{fore} {last}".strip() if last or fore else "").strip()
        if name:
            out.append(name)
        if len(out) >= n:
            break
    return out

def parse_article_types(cit: ET.Element) -> List[str]:
    return [text_or_none(pt) for pt in cit.findall(".//PublicationTypeList/PublicationType") if text_or_none(pt)]

def parse_mesh_terms(cit: ET.Element) -> List[str]:
    terms = []
    for mh in cit.findall(".//MeshHeadingList/MeshHeading/DescriptorName"):
        t = text_or_none(mh)
        if t:
            terms.append(t)
    return terms

def extract_citations(cit: ET.Element) -> List[str]:
    cited = []
    for ref in cit.findall(".//ReferenceList/Reference"):
        for aid in ref.findall(".//ArticleIdList/ArticleId"):
            if (aid.get("IdType", "") or "").lower() == "pubmed":
                pmid = (aid.text or "").strip()
                if pmid:
                    cited.append(pmid)
    # de-dup while preserving order
    return list(dict.fromkeys(cited))

def parse_abstract(cit: ET.Element) -> str:
    texts = []
    for node in cit.findall(".//Abstract/AbstractText"):
        label = node.get("Label")
        t = text_or_none(node)
        if not t:
            continue
        texts.append(f"{label}: {t}" if label else t)
    return "\n\n".join(texts).strip()

def esearch_day(y: int, m: int, d: int) -> Tuple[int, str, str]:
    day = f"{y:04d}/{m:02d}/{d:02d}"
    term = f'("{day}"[PDat] : "{day}"[PDat])'
    params = {"db": "pubmed", "term": term, "retmode": "json", "usehistory": "y", "retmax": 0}
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY
    r = requests.get(ESEARCH_URL, params=params, headers=HEADERS, timeout=60)
    r.raise_for_status()
    js = r.json()["esearchresult"]
    count = int(js.get("count", 0))
    return count, js["webenv"], js["querykey"]

def efetch_history_batch(webenv: str, query_key: str, retstart: int, retmax: int) -> List[ET.Element]:
    params = {"db": "pubmed", "WebEnv": webenv, "query_key": query_key,
              "retmode": "xml", "retstart": retstart, "retmax": retmax}
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY
    r = requests.get(EFETCH_URL, params=params, headers=HEADERS, timeout=120)
    r.raise_for_status()
    root = ET.fromstring(r.text)
    return list(root.findall("./PubmedArticle"))

def store_records(conn: sqlite3.Connection, recs: List[dict]):
    now = utc_iso_now()
    with conn:
        for r in recs:
            conn.execute(
                "INSERT OR REPLACE INTO articles "
                "(pmid, title, authors, abstract, journal, pub_date, article_types, mesh_terms, has_refs, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    r["pmid"], r["title"], r["authors_json"], r["abstract"], r["journal"], r["pub_date"],
                    r["article_types_json"], r["mesh_terms_json"], 1 if r["has_refs"] else 0, now
                )
            )
            for c in r["citations"]:
                conn.execute(
                    "INSERT OR IGNORE INTO article_citations (pmid, cited_pmid, source) VALUES (?,?,?)",
                    (r["pmid"], c, "ReferenceList")
                )

def day_iter(end_day: date, months: int, start_day: Optional[date]) -> List[date]:
    if start_day:
        # iterate inclusive from end_day down to start_day
        cur = end_day
        days = []
        while cur >= start_day:
            days.append(cur)
            cur = cur - timedelta(days=1)
        return days
    else:
        start = end_day - timedelta(days=months*30)  # approximate 3 months as 90 days
        cur = end_day
        days = []
        while cur > start:
            days.append(cur)
            cur = cur - timedelta(days=1)
        return days

def already_done(conn: sqlite3.Connection, day_str: str) -> bool:
    row = conn.execute("SELECT 1 FROM fetch_log WHERE day = ?", (day_str,)).fetchone()
    return bool(row)

def log_day(conn: sqlite3.Connection, day_str: str, found: int, stored: int, started: str, finished: str, notes: str = ""):
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO fetch_log (day, found, stored, started_at, finished_at, notes) VALUES (?,?,?,?,?,?)",
            (day_str, found, stored, started, finished, notes)
        )

def fetch_one_day(conn: sqlite3.Connection, target: date, max_per_day: int) -> Tuple[int, int]:
    y, m, d = target.year, target.month, target.day
    day_str = target.strftime("%Y-%m-%d")
    print(f"\n[DAY] {day_str} — starting")

    # esearch
    total, webenv, qk = esearch_day(y, m, d)
    cap = min(total, max_per_day)
    print(f"[INFO] PubMed reports {total} records for {day_str}; fetching up to {cap}.")

    fetched = 0
    retstart = 0
    while retstart < cap:
        take = min(CHUNK, cap - retstart)
        try:
            articles = efetch_history_batch(webenv, qk, retstart, take)
        except requests.HTTPError as e:
            print(f"[WARN] EFetch retstart={retstart} failed: {e}. Retrying in 3s…")
            time.sleep(3)
            articles = efetch_history_batch(webenv, qk, retstart, take)

        recs = []
        for art in articles:
            cit = art.find("./MedlineCitation")
            artc = art.find("./MedlineCitation/Article")
            if cit is None or artc is None:
                continue

            pmid = text_or_none(cit.find("./PMID"))
            if not pmid:
                continue

            title = text_or_none(artc.find("./ArticleTitle"))
            journal = text_or_none(artc.find("./Journal/Title"))
            pub_date = parse_pub_date(cit)
            abstract = parse_abstract(cit)

            authors = first_n_authors(cit, n=10)
            types = parse_article_types(cit)
            mesh = parse_mesh_terms(cit)
            cited = extract_citations(cit)

            recs.append({
                "pmid": pmid,
                "title": title,
                "authors_json": json.dumps(authors, ensure_ascii=False),
                "abstract": abstract,
                "journal": journal,
                "pub_date": pub_date,
                "article_types_json": json.dumps(types, ensure_ascii=False),
                "mesh_terms_json": json.dumps(mesh, ensure_ascii=False),
                "has_refs": bool(cited),
                "citations": cited,
            })

        store_records(conn, recs)
        fetched += len(recs)
        retstart += take
        print(f"[INFO] {day_str}: stored {fetched}/{cap} (this page {len(recs)})")

        # rate limit
        time.sleep(0.34 if NCBI_API_KEY else 1.0)

    return total, fetched

def parse_args():
    ap = argparse.ArgumentParser(description="Download PubMed abstracts day-by-day, moving backwards.")
    ap.add_argument("--db", default=DB_PATH_DEFAULT, help=f"SQLite DB path (default {DB_PATH_DEFAULT})")
    ap.add_argument("--end", default=date.today().strftime("%Y-%m-%d"),
                    help="End day (YYYY-MM-DD), default today")
    ap.add_argument("--months", type=int, default=3,
                    help="How many months back to walk if --start not provided (default 3, ~90 days)")
    ap.add_argument("--start", default=None,
                    help="Optional explicit start day (YYYY-MM-DD). If given, overrides --months.")
    ap.add_argument("--max-per-day", type=int, default=MAX_PER_DAY_DEFAULT,
                    help=f"Per-day cap (default {MAX_PER_DAY_DEFAULT})")
    ap.add_argument("--force", action="store_true",
                    help="Re-fetch days even if logged in fetch_log")
    return ap.parse_args()

def main():
    args = parse_args()
    end_day = datetime.strptime(args.end, "%Y-%m-%d").date()
    start_day = datetime.strptime(args.start, "%Y-%m-%d").date() if args.start else None

    conn = sqlite3.connect(args.db)
    conn.execute("PRAGMA journal_mode=WAL;")
    ensure_schema(conn)

    days = day_iter(end_day, args.months, start_day)

    for target in days:
        day_str = target.strftime("%Y-%m-%d")
        if not args.force and already_done(conn, day_str):
            print(f"[SKIP] {day_str} already in fetch_log (use --force to re-fetch).")
            continue

        started = utc_iso_now()
        try:
            total, stored = fetch_one_day(conn, target, args.max_per_day)
            finished = utc_iso_now()
            note = "" if stored >= min(total, args.max_per_day) else "truncated_or_empty"
            log_day(conn, day_str, total, stored, started, finished, note)
        except Exception as e:
            finished = utc_iso_now()
            log_day(conn, day_str, 0, 0, started, finished, f"error: {e}")
            print(f"[ERROR] {day_str} failed: {e}")

    conn.close()
    print("\n[DONE] Daily PubMed fetch complete.")

if __name__ == "__main__":
    main()