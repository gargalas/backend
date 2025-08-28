#!/usr/bin/env python3
"""
Fetch PubMed articles about intracranial aneurysm TREATMENT from the last 6 months
and upsert them into a local SQLite database `articles.db` for embedding.

- Filters: intracranial/cerebral/brain aneurysm + treatment modalities
- Date window: last 6 months from today (publication date)
- Fields stored: pmid, title, abstract, journal, pub_date, article_types, mesh_terms, created_at

Usage:
  source .venv311/bin/activate
  python fetch_and_store_pubmed_aneurysm.py

Env (optional but recommended for PubMed politeness/throughput):
  NCBI_EMAIL="you@example.com"
  NCBI_API_KEY="your_ncbi_key"

This script is idempotent: it upserts on pmid.
"""

import os
import sys
import time
import json
import math
import sqlite3
import html
import logging
import requests
from datetime import datetime, timedelta
from urllib.parse import quote_plus
import xml.etree.ElementTree as ET

# ---------------------------
# Configuration
# ---------------------------
DB_PATH = os.getenv("ARTICLES_DB", "articles.db")

NCBI_EMAIL = os.getenv("NCBI_EMAIL", "")
NCBI_API_KEY = os.getenv("NCBI_API_KEY", "")

# PubMed endpoints
ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH  = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

# Retmax per EFetch batch
BATCH = 200

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="[%(levelname)s] %(message)s"
)
log = logging.getLogger("aneurysm-fetch")

# ---------------------------
# Utilities
# ---------------------------
def six_month_window(today=None):
    """Return (mindate, maxdate) YYYY/MM/DD strings for the last ~6 months."""
    if today is None:
        today = datetime.utcnow().date()
    mindate = today - timedelta(days=182)  # ~6 months
    return mindate.strftime("%Y/%m/%d"), today.strftime("%Y/%m/%d")

def build_query():
    """
    Tight PubMed query focusing on intracranial aneurysm treatment.
    Uses MeSH + Title/Abstract synonyms + treatment modality keywords.
    """
    aneurysm = (
        '(Intracranial Aneurysm[MeSH Terms] '
        'OR cerebral aneurysm[Title/Abstract] '
        'OR intracranial aneurysm[Title/Abstract] '
        'OR brain aneurysm[Title/Abstract])'
    )
    treatment = (
        '('
        'treat*[Title/Abstract] OR endovascular[Title/Abstract] OR "flow diverter"[Title/Abstract] '
        'OR coiling[Title/Abstract] OR "stent assisted"[Title/Abstract] OR clipping[Title/Abstract] '
        'OR thrombectomy[Title/Abstract] OR "intrasaccular"[Title/Abstract] OR WEB[Title/Abstract] '
        'OR "pipeline"[Title/Abstract] OR "flow diversion"[Title/Abstract]'
        ')'
    )
    # Exclude obvious non-treatment if needed (optional; commented):
    # exclude = 'NOT (rupture risk[Title/Abstract] OR screening[Title/Abstract])'
    term = f"{aneurysm} AND {treatment}"
    return term

def esearch_ids(term, mindate, maxdate):
    """
    ESearch to get all PMIDs within date window. Returns list of PMIDs (strings).
    Uses datetype=dp (publication date).
    """
    params = {
        "db": "pubmed",
        "term": term,
        "retmode": "json",
        "retmax": 0,
        "datetype": "pdat",
        "mindate": mindate,   # "YYYY/MM/DD"
        "maxdate": maxdate,   # "YYYY/MM/DD"
    }
    if NCBI_EMAIL:
        params["email"] = NCBI_EMAIL
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY

    log.info(f"ESearch window: {mindate} → {maxdate}")
    r = requests.get(ESEARCH, params=params, timeout=30)
    r.raise_for_status()
    js = r.json()
    count = int(js["esearchresult"]["count"])
    log.info(f"Found {count} PMIDs matching filters.")

    pmids = []
    retmax = 10000  # pull ids in large chunks
    for start in range(0, count, retmax):
        p = params.copy()
        p["retmax"] = retmax
        p["retstart"] = start
        rr = requests.get(ESEARCH, params=p, timeout=60)
        rr.raise_for_status()
        j = rr.json()
        ids = j["esearchresult"].get("idlist", [])
        pmids.extend(ids)
        log.info(f"- fetched id page {start}-{start+len(ids)-1} ({len(pmids)}/{count})")
        time.sleep(0.34)  # be polite

    return pmids

def efetch_details(pmids):
    """
    EFetch XML for a batch of PMIDs. Yields parsed dicts.
    """
    params = {
        "db": "pubmed",
        "retmode": "xml",
        "id": ",".join(pmids),
    }
    if NCBI_EMAIL:
        params["email"] = NCBI_EMAIL
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY

    r = requests.get(EFETCH, params=params, timeout=120)
    r.raise_for_status()
    root = ET.fromstring(r.text)

    for article in root.findall(".//PubmedArticle"):
        try:
            yield parse_article_xml(article)
        except Exception as e:
            log.warning(f"Parse error on one record: {e}")

def _text(elem):
    return (elem.text or "").strip() if elem is not None else ""

def parse_article_xml(node):
    """
    Parse a PubmedArticle XML node into a dict with our fields.
    """
    med = node.find("./MedlineCitation")
    art = med.find("./Article") if med is not None else None

    pmid = _text(med.find("./PMID")) if med is not None else ""
    title = _text(art.find("./ArticleTitle")) if art is not None else ""

    # Abstract (may have multiple sections)
    abstract_texts = []
    for ab in node.findall(".//Abstract/AbstractText"):
        # AbstractText may have labels; include them for context
        label = ab.attrib.get("Label")
        txt = (ab.text or "").strip()
        if label:
            abstract_texts.append(f"{label}: {txt}")
        else:
            abstract_texts.append(txt)
    abstract = " ".join([t for t in abstract_texts if t]).strip()

    journal = _text(node.find(".//Journal/Title"))

    # Pub date: try Year/Month/Day, fallback to Year only
    year = _text(node.find(".//JournalIssue/PubDate/Year"))
    month = _text(node.find(".//JournalIssue/PubDate/Month"))
    day = _text(node.find(".//JournalIssue/PubDate/Day"))
    # Normalize month (can be 'Aug')
    pub_date = " ".join([p for p in [year, month, day] if p]).strip()

    # Publication types
    types = []
    for pt in node.findall(".//PublicationTypeList/PublicationType"):
        t = (pt.text or "").strip()
        if t:
            types.append(t)

    # MeSH terms
    mesh_terms = []
    for mh in node.findall(".//MeshHeading"):
        d = _text(mh.find("./DescriptorName"))
        q = _text(mh.find("./QualifierName"))
        if d and q:
            mesh_terms.append(f"{d}--{q}")
        elif d:
            mesh_terms.append(d)

    return {
        "pmid": pmid,
        "title": html.unescape(title).strip(),
        "abstract": html.unescape(abstract).strip(),
        "journal": journal,
        "pub_date": pub_date,
        "article_types": types,
        "mesh_terms": mesh_terms,
    }

# ---------------------------
# SQLite storage
# ---------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
  pmid TEXT PRIMARY KEY,
  title TEXT,
  abstract TEXT,
  journal TEXT,
  pub_date TEXT,
  article_types TEXT,   -- JSON
  mesh_terms TEXT,      -- JSON
  created_at TEXT
);
"""

UPSERT = """
INSERT INTO articles (pmid, title, abstract, journal, pub_date, article_types, mesh_terms, created_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(pmid) DO UPDATE SET
  title=excluded.title,
  abstract=excluded.abstract,
  journal=excluded.journal,
  pub_date=excluded.pub_date,
  article_types=excluded.article_types,
  mesh_terms=excluded.mesh_terms,
  created_at=excluded.created_at;
"""

def ensure_db(conn):
    conn.execute(SCHEMA)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_articles_pubdate ON articles(pub_date);")
    conn.commit()

def upsert_batch(conn, rows):
    with conn:
        for r in rows:
            conn.execute(
                UPSERT,
                (
                    r["pmid"], r["title"], r["abstract"], r["journal"], r["pub_date"],
                    json.dumps(r["article_types"], ensure_ascii=False),
                    json.dumps(r["mesh_terms"], ensure_ascii=False),
                    datetime.utcnow().isoformat() + "Z",
                )
            )

# ---------------------------
# Main
# ---------------------------
def main():
    term = build_query()
    mindate, maxdate = six_month_window()
    log.info(f"Query: {term}")
    pmids = esearch_ids(term, mindate, maxdate)
    if not pmids:
        log.warning("No PMIDs found for the given filters.")
        return

    # Open DB
    conn = sqlite3.connect(DB_PATH)
    ensure_db(conn)

    total_new = 0
    for i in range(0, len(pmids), BATCH):
        batch_ids = pmids[i:i+BATCH]
        log.info(f"EFetch {i+1}-{i+len(batch_ids)} / {len(pmids)}")
        records = list(efetch_details(batch_ids))

        # Filter out junk: require title or abstract; prefer treatment context but we already filtered the query
        cleaned = []
        for rec in records:
            if not rec.get("pmid"):
                continue
            title = (rec.get("title") or "").strip()
            abstract = (rec.get("abstract") or "").strip()
            if not title and not abstract:
                continue
            cleaned.append(rec)

        upsert_batch(conn, cleaned)
        total_new += len(cleaned)
        time.sleep(0.34)

    conn.close()
    log.info(f"Upserted {total_new} records into {DB_PATH}.")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.warning("Interrupted by user")
        sys.exit(1)
