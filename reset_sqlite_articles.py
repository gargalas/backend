# reset_sqlite_articles.py
import sqlite3, os
DB = os.environ.get("USER_DB", "user_data.db")
conn = sqlite3.connect(DB)
cur = conn.cursor()

print("[WARN] Dropping article tables …")
cur.executescript("""
DROP TABLE IF EXISTS article_citations;
DROP TABLE IF EXISTS article_concepts;
DROP TABLE IF EXISTS article_features;
DROP TABLE IF EXISTS articles;
""")

print("[INFO] Recreating article tables …")
cur.executescript("""
CREATE TABLE IF NOT EXISTS articles (
  pmid TEXT PRIMARY KEY,
  title TEXT,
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
""")
conn.commit()
conn.execute("VACUUM")
conn.close()
print("[DONE] SQLite article tables reset.")