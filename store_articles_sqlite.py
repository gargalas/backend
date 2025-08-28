# store_articles_sqlite.py
import sqlite3, xmltodict
from datetime import datetime, timezone

DB_PATH = "articles.db"

def _to_text(v):
    if v is None: return ""
    if isinstance(v, str): return v.strip()
    if isinstance(v, dict):
        if "#text" in v and isinstance(v["#text"], str):
            return v["#text"].strip()
        return " ".join(_to_text(x) for x in v.values() if x).strip()
    if isinstance(v, list): return " ".join(_to_text(x) for x in v if x).strip()
    return str(v).strip()

def _extract_abstract(art):
    a = art["MedlineCitation"]["Article"].get("Abstract")
    if not a: return ""
    t = a.get("AbstractText", "")
    if isinstance(t, list):
        return "\n".join(_to_text(x if not isinstance(x, dict) else x.get("#text") or x) for x in t if x).strip()
    return _to_text(t)

def _extract_types(art):
    pt = art["MedlineCitation"]["Article"].get("PublicationTypeList", {})
    items = pt.get("PublicationType", [])
    if isinstance(items, dict): items = [items]
    return [ _to_text(it) for it in items if it ]

def _extract_mesh(art):
    ml = art["MedlineCitation"].get("MeshHeadingList", {})
    items = ml.get("MeshHeading", [])
    if isinstance(items, dict): items = [items]
    out = []
    for it in items:
        if isinstance(it, dict):
            out.append(_to_text(it.get("DescriptorName")))
    return [x for x in out if x]

def main():
    # schema
    conn = sqlite3.connect(DB_PATH)
    cur  = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS articles (
      pmid TEXT PRIMARY KEY,
      title TEXT,
      abstract TEXT,
      journal TEXT,
      pub_date TEXT,
      article_types TEXT,   -- JSON-ish (comma-separated for MVP)
      mesh_terms TEXT,      -- comma-separated for MVP
      created_at TEXT
    )
    """)
    conn.commit()

    with open("pubmed_results.xml") as f:
        data = xmltodict.parse(f.read())

    articles = data.get("PubmedArticleSet", {}).get("PubmedArticle", [])
    if isinstance(articles, dict):
        articles = [articles]

    saved = 0
    for art in articles:
        pmid = _to_text(art["MedlineCitation"]["PMID"]["#text"])
        article = art["MedlineCitation"]["Article"]
        title = _to_text(article.get("ArticleTitle", ""))
        journal = _to_text(article.get("Journal", {}).get("Title", ""))

        pd = article.get("Journal", {}).get("JournalIssue", {}).get("PubDate", {})
        year  = _to_text(pd.get("Year") or pd.get("MedlineDate") or "")
        month = _to_text(pd.get("Month", ""))
        day   = _to_text(pd.get("Day", ""))
        pub_date = " ".join([x for x in [year, month, day] if x]).strip()

        abstract = _extract_abstract(art)
        types    = _extract_types(art)
        mesh     = _extract_mesh(art)

        cur.execute("""
        INSERT INTO articles (pmid, title, abstract, journal, pub_date, article_types, mesh_terms, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(pmid) DO UPDATE SET
          title=excluded.title,
          abstract=excluded.abstract,
          journal=excluded.journal,
          pub_date=excluded.pub_date,
          article_types=excluded.article_types,
          mesh_terms=excluded.mesh_terms
        """, (
            pmid, title, abstract, journal, pub_date,
            ",".join(types), ",".join(mesh),
            datetime.now(timezone.utc).isoformat()
        ))
        saved += 1

    conn.commit()
    conn.close()
    print(f"Stored/updated {saved} articles in SQLite ({DB_PATH}).")

if __name__ == "__main__":
    main()
