#!/usr/bin/env python3
import os
import sqlite3
import time
import requests
import json
import argparse
from datetime import datetime, timedelta, timezone
from typing import List, Tuple, Optional
from xml.etree import ElementTree as ET

# -----------------------
# Config (defaults; can be overridden by CLI flags)
# -----------------------
DAYS_DEFAULT = 30
MAX_COUNT_DEFAULT = 10_000        # <-- default cap requested
CHUNK = 200                       # efetch page size
DB_PATH = "articles.db"
NCBI_API_KEY = os.getenv("NCBI_API_KEY")  # optional but recommended

ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH_URL  = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

HEADERS = {"User-Agent": "brevmd-pubmed-fetch/1.1 (+contact: you@example.com)"}

# -----------------------
# Helpers
# -----------------------
def utc_iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def ensure_schema(conn: sqlite3.Connection):
    conn.executescript("""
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
""")

def _esearch(term: str) -> Tuple[int, str, str]:
    params = {
        "db": "pubmed",
        "term": term,
        "retmode": "json",
        "usehistory": "y",
        "retmax": 0,  # history only; we’ll efetch via WebEnv/query_key
    }
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY

    r = requests.get(ESEARCH_URL, params=params, headers=HEADERS, timeout=60)
    r.raise_for_status()
    js = r.json()["esearchresult"]
    count = int(js.get("count", 0))
    return count, js["webenv"], js["querykey"]

def esearch_last_days(days: int) -> Tuple[int, str, str]:
    date_from = (datetime.utcnow() - timedelta(days=days)).strftime("%Y/%m/%d")
    term = f'("{date_from}"[PDat] : "3000"[PDat])'
    return _esearch(term)

def esearch_date_range(start_iso: str, end_iso: str) -> Tuple[int, str, str]:
    """
    start_iso/end_iso: YYYY-MM-DD
    PubMed expects YYYY/MM/DD inside [PDat]
    """
    try:
        start_dt = datetime.strptime(start_iso, "%Y-%m-%d")
        end_dt   = datetime.strptime(end_iso, "%Y-%m-%d")
    except ValueError:
        raise SystemExit("ERROR: --start and --end must be in YYYY-MM-DD format")

    if end_dt < start_dt:
        raise SystemExit("ERROR: --end must be on/after --start")

    s = start_dt.strftime("%Y/%m/%d")
    e = end_dt.strftime("%Y/%m/%d")
    term = f'("{s}"[PDat] : "{e}"[PDat])'
    return _esearch(term)

def text_or_none(node: Optional[ET.Element]) -> str:
    if node is None:
        return ""
    return "".join(node.itertext()).strip()

def parse_pub_date(cit: ET.Element) -> str:
    date = cit.find(".//Journal/JournalIssue/PubDate")
    if date is not None:
        parts = [text_or_none(date.find("Year")), text_or_none(date.find("Month")), text_or_none(date.find("Day"))]
        joined = " ".join([p for p in parts if p])
        return joined.strip()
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
            if aid.get("IdType", "").lower() == "pubmed":
                pmid = (aid.text or "").strip()
                if pmid:
                    cited.append(pmid)
    return list(dict.fromkeys(cited))

def parse_abstract(cit: ET.Element) -> str:
    texts = []
    for node in cit.findall(".//Abstract/AbstractText"):
        label = node.get("Label")
        t = text_or_none(node)
        if not t:
            continue
        if label:
            texts.append(f"{label}: {t}")
        else:
            texts.append(t)
    return "\n\n".join(texts).strip()

def efetch_history_batch(webenv: str, query_key: str, retstart: int, retmax: int) -> List[ET.Element]:
    params = {
        "db": "pubmed",
        "WebEnv": webenv,
        "query_key": query_key,
        "retmode": "xml",
        "retstart": retstart,
        "retmax": retmax,
    }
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

def main():
    # ---- CLI args
    p = argparse.ArgumentParser(description="Fetch PubMed abstracts into SQLite with date-range support.")
    p.add_argument("--start", help="Start date (YYYY-MM-DD)", default=None)
    p.add_argument("--end",   help="End date (YYYY-MM-DD)",   default=None)
    p.add_argument("--days",  type=int, default=DAYS_DEFAULT,
                   help=f"Fallback: last N days (default {DAYS_DEFAULT}) if --start/--end not provided")
    p.add_argument("--max",   type=int, default=MAX_COUNT_DEFAULT,
                   help=f"Max records to fetch (default {MAX_COUNT_DEFAULT})")
    p.add_argument("--db",    default=DB_PATH, help=f"SQLite path (default {DB_PATH})")
    args = p.parse_args()

    conn = sqlite3.connect(args.db)
    conn.execute("PRAGMA journal_mode=WAL;")
    ensure_schema(conn)

    # ---- choose search strategy
    if args.start and args.end:
        total, webenv, qk = esearch_date_range(args.start, args.end)
        daterange_str = f"{args.start} → {args.end}"
    else:
        total, webenv, qk = esearch_last_days(args.days)
        daterange_str = f"last {args.days} days"

    cap = min(total, max(0, args.max))
    print(f"[INFO] Found {total} in {daterange_str}; fetching up to {cap}.")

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
        print(f"[INFO] Stored {fetched}/{cap} (this page {len(recs)})")

        # Respect NCBI rate limits (API key holders can be faster)
        time.sleep(0.34 if NCBI_API_KEY else 1.0)

    conn.close()
    print("[DONE] PubMed fetch complete.")

if __name__ == "__main__":
    main()