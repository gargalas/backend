#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, sys, time, json, math, sqlite3, argparse, re
from datetime import datetime, UTC
from typing import List, Dict, Tuple, Optional
from pathlib import Path
import requests
import xml.etree.ElementTree as ET

APP_DIR = Path(__file__).resolve().parent
DB_PATH = str(APP_DIR / "user_data.db")

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "brevmd-refresh/1.0 (+contact via email)"})

# ---------- Args ----------
def get_args():
    p = argparse.ArgumentParser()
    p.add_argument("--no-embed", action="store_true", help="Skip embedding+index upload")
    p.add_argument("--mode", choices=["idlist","history"], default="idlist",
                   help="idlist: page with retstart; history: use WebEnv+QueryKey")
    p.add_argument("--chunk", type=int, default=200, help="EFetch chunk size (<=200)")
    p.add_argument("--since-days", type=int, default=7, help="Days back from today")
    p.add_argument("--query", type=str, default=None, help="Additional PubMed query")
    p.add_argument("--limit", type=int, default=None, help="Optional max articles (for testing)")
    p.add_argument("--email", type=str, default=os.getenv("NCBI_EMAIL", "email@example.com"))
    p.add_argument("--api-key", type=str, default=os.getenv("NCBI_API_KEY", None))
    p.add_argument("--verbose", action="store_true")
    return p.parse_args()

# ---------- DB ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
  pmid TEXT PRIMARY KEY,
  title TEXT,
  abstract TEXT,
  journal TEXT,
  pub_date TEXT,
  mesh_terms TEXT,        -- JSON
  article_types TEXT,     -- JSON
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS article_citations (
  pmid TEXT NOT NULL,
  cited_pmid TEXT NOT NULL,
  source TEXT,
  PRIMARY KEY (pmid, cited_pmid)
);

CREATE TABLE IF NOT EXISTS article_concepts (
  pmid TEXT NOT NULL,
  concept TEXT NOT NULL,
  weight REAL,
  PRIMARY KEY (pmid, concept)
);

CREATE TABLE IF NOT EXISTS article_features (
  pmid TEXT PRIMARY KEY,
  evidence_level REAL,
  recency_score REAL
);
"""

def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(SCHEMA)
    return conn

def clear_article_tables(conn: sqlite3.Connection):
    with conn:
        conn.execute("DELETE FROM articles;")
        conn.execute("DELETE FROM article_citations;")
        conn.execute("DELETE FROM article_concepts;")
        conn.execute("DELETE FROM article_features;")

# ---------- Helpers ----------
def now_iso() -> str:
    return datetime.now(UTC).isoformat()

def backoff_sleep(i: int):
    time.sleep(min(30, 1.5 * (2 ** i)))

def _params(base: Dict[str, str], args) -> Dict[str, str]:
    out = dict(base)
    if args.email: out["email"] = args.email
    if args.api_key: out["api_key"] = args.api_key
    out["tool"] = "brevmd-refresh"
    return out

def esearch_count(args) -> Tuple[int, Optional[str], Optional[str]]:
    """
    Return (count, WebEnv, QueryKey) if using history, else (count, None, None).
    """
    end = datetime.now(UTC).date()
    start = end.fromordinal(end.toordinal() - max(1, args.since_days))
    base_q = f'("{start:%Y/%m/%d}"[PDAT] : "{end:%Y/%m/%d}"[PDAT])'
    if args.query:
        base_q = f"({base_q}) AND ({args.query})"

    params = _params({
        "db":"pubmed",
        "term": base_q,
        "retmode":"json",
        "retmax":"0",
        "usehistory":"y" if args.mode=="history" else "n",
    }, args)

    for i in range(6):
        r = SESSION.get(f"{EUTILS}/esearch.fcgi", params=params, timeout=30)
        if r.status_code != 200:
            if args.verbose: print(f"[WARN] esearch status {r.status_code}, retry…", file=sys.stderr)
            backoff_sleep(i); continue
        try:
            js = r.json()
            es = js.get("esearchresult", {})
            count = int(es.get("count", 0))
            webenv = es.get("webenv")
            qk = es.get("querykey")
            mode_str = "history" if args.mode=="history" else "idlist"
            print(f"[INFO] ESearch({mode_str}) count={count} query={args.query}", flush=True)
            return count, webenv if args.mode=="history" else None, qk if args.mode=="history" else None
        except Exception:
            # Non-JSON fallback: try to parse XML and extract Count
            try:
                root = ET.fromstring(r.text)
                cnt = int(root.findtext(".//Count", default="0"))
                we = root.findtext(".//WebEnv")
                qk = root.findtext(".//QueryKey")
                print(f"[INFO] ESearch(XML fallback) count={cnt}", flush=True)
                return cnt, (we if args.mode=="history" else None), (qk if args.mode=="history" else None)
            except Exception as e:
                if args.verbose:
                    print(f"[WARN] esearch parse failed: {e}\n{r.text[:400]}", file=sys.stderr)
                backoff_sleep(i)
                continue
    raise RuntimeError("ESearch failed after retries")

def esearch_fetch_ids(term: str, start: int, retmax: int, args) -> List[str]:
    """
    Robust ID fetch for idlist paging. Falls back to XML if JSON decode fails.
    """
    params = _params({
        "db":"pubmed",
        "term": term,
        "retmode":"json",
        "retstart": str(start),
        "retmax": str(retmax),
    }, args)
    for i in range(6):
        r = SESSION.get(f"{EUTILS}/esearch.fcgi", params=params, timeout=30)
        if r.status_code != 200:
            if args.verbose: print(f"[WARN] esearch ids status {r.status_code}, retry…", file=sys.stderr)
            backoff_sleep(i); continue
        # try JSON
        try:
            js = r.json()
            ids = js.get("esearchresult", {}).get("idlist", [])
            if isinstance(ids, list):
                return ids
        except Exception:
            pass
        # fallback XML
        try:
            root = ET.fromstring(r.text)
            ids = [e.text for e in root.findall(".//IdList/Id") if e.text]
            if ids:
                return ids
        except Exception as e:
            if args.verbose:
                print(f"[WARN] esearch ids XML parse failed: {e}\n{r.text[:400]}", file=sys.stderr)
        backoff_sleep(i)
    raise RuntimeError("esearch_fetch_ids failed after retries")

def esearch_term(args) -> str:
    end = datetime.now(UTC).date()
    start = end.fromordinal(end.toordinal() - max(1, args.since_days))
    base_q = f'("{start:%Y/%m/%d}"[PDAT] : "{end:%Y/%m/%d}"[PDAT])'
    if args.query:
        base_q = f"({base_q}) AND ({args.query})"
    return base_q

def efetch_xml_by_ids(id_batch: List[str], args) -> str:
    params = _params({
        "db":"pubmed",
        "id": ",".join(id_batch),
        "retmode":"xml",
    }, args)
    for i in range(6):
        r = SESSION.get(f"{EUTILS}/efetch.fcgi", params=params, timeout=60)
        if r.status_code == 200 and r.text.strip().startswith("<?xml"):
            return r.text
        if args.verbose:
            print(f"[WARN] efetch status={r.status_code}, retry…", file=sys.stderr)
        backoff_sleep(i)
    raise RuntimeError("EFetch failed after retries")

def parse_article(elem: ET.Element) -> Dict:
    ns = ""
    get = lambda path: elem.findtext(path, default="").strip()
    pmid = get("./MedlineCitation/PMID")
    title = get("./MedlineCitation/Article/ArticleTitle")
    abstract = " ".join([abst.text.strip() for abst in elem.findall(".//AbstractText") if abst is not None and abst.text]) or ""
    journal = get(".//Journal/Title")
    year = get(".//JournalIssue/PubDate/Year")
    med = get(".//JournalIssue/PubDate/MedlineDate")
    pub_date = (year or med or "").strip()

    mesh_terms = [mh.text.strip() for mh in elem.findall(".//MeshHeading/DescriptorName") if mh is not None and mh.text]
    types = [pt.text.strip() for pt in elem.findall(".//PublicationTypeList/PublicationType") if pt is not None and pt.text]

    citations = []
    for ref in elem.findall(".//ReferenceList/Reference/ArticleIdList/ArticleId[@IdType='pubmed']"):
        if ref.text:
            citations.append(ref.text.strip())

    return {
        "pmid": pmid,
        "title": title,
        "abstract": abstract,
        "journal": journal,
        "pub_date": pub_date,
        "mesh_terms": mesh_terms,
        "article_types": types,
        "citations": citations,
    }

def store_articles(conn: sqlite3.Connection, recs: List[Dict]):
    now = now_iso()
    with conn:
        for r in recs:
            conn.execute(
                "INSERT OR REPLACE INTO articles "
                "(pmid,title,abstract,journal,pub_date,mesh_terms,article_types,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    r["pmid"], r["title"], r["abstract"], r["journal"], r["pub_date"],
                    json.dumps(r["mesh_terms"], ensure_ascii=False),
                    json.dumps(r["article_types"], ensure_ascii=False),
                    now
                )
            )
            for c in r.get("citations", []):
                conn.execute(
                    "INSERT OR IGNORE INTO article_citations (pmid, cited_pmid, source) VALUES (?,?,?)",
                    (r["pmid"], c, "ReferenceList")
                )

# ---------- Main ----------
def main():
    args = get_args()
    chunk = max(1, min(200, int(args.chunk)))

    conn = db_conn()
    clear_article_tables(conn)
    print("[WARN] Cleared articles + graph tables. (User tables untouched.)")

    count, webenv, qk = esearch_count(args)
    if count == 0:
        print("[INFO] No articles in window.", flush=True); return

    total_stored = 0

    if args.mode == "idlist":
        term = esearch_term(args)
        ID_WIN = 10000
        start = 0
        while start < count:
            retmax = min(ID_WIN, count - start)
            ids = esearch_fetch_ids(term, start, retmax, args)
            if args.limit:
                ids = ids[: max(0, args.limit - total_stored)]
            if not ids:
                break
            # fetch details in chunks of <=200
            for i in range(0, len(ids), chunk):
                batch = ids[i:i+chunk]
                xml = efetch_xml_by_ids(batch, args)
                root = ET.fromstring(xml)
                recs = [parse_article(a) for a in root.findall(".//PubmedArticle")]
                store_articles(conn, recs)
                total_stored += len(recs)
                if args.verbose:
                    print(f"[INFO] Stored {len(recs)} (total {total_stored})")
                if args.limit and total_stored >= args.limit:
                    break
            print(f"[INFO] Window {start}-{start+retmax-1}: stored {total_stored} (total {total_stored})", flush=True)
            if args.limit and total_stored >= args.limit:
                break
            start += retmax

    else:  # history mode
        if not webenv or not qk:
            raise RuntimeError("history mode requested but WebEnv/QueryKey not returned.")
        # Walk in virtual retstart using history by calling efetch with retstart/retmax (<=200)
        fetched = 0
        while fetched < count:
            retmax = min(chunk, count - fetched)
            params = _params({
                "db":"pubmed", "retmode":"xml",
                "query_key": qk, "WebEnv": webenv,
                "retstart": str(fetched), "retmax": str(retmax)
            }, args)
            # robust efetch
            for i in range(6):
                r = SESSION.get(f"{EUTILS}/efetch.fcgi", params=params, timeout=60)
                if r.status_code == 200 and r.text.strip().startswith("<?xml"):
                    root = ET.fromstring(r.text)
                    recs = [parse_article(a) for a in root.findall(".//PubmedArticle")]
                    store_articles(conn, recs)
                    total_stored += len(recs)
                    break
                backoff_sleep(i)
            fetched += retmax
            print(f"[INFO] EFetch {fetched-retmax+1}-{fetched} / {count}")

    # Skip embedding when --no-embed
    if args.no_embed:
        pass
    else:
        # Placeholder: You already have a separate embed pipeline.
        print("[INFO] Embedding step omitted in this script; run your embed job separately.")

    # Post-run counts
    def _count(tbl):
        try:
            return conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        except Exception:
            return None
    print("sqlite3 user_data.db 'SELECT COUNT(*) FROM articles;'", flush=True)
    print("sqlite3 user_data.db 'SELECT COUNT(*) FROM article_citations;'", flush=True)
    print(f"[DONE] articles={_count('articles')} citations={_count('article_citations')}")

if __name__ == "__main__":
    main()