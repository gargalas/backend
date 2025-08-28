#!/usr/bin/env python3
"""
avg_tokens.py — Token length stats for titles/abstracts in your SQLite DB.

Defaults:
  - DB: user_data.db
  - Table: articles(pmid, title, abstract)
  - Tokenizer: NeuML/pubmedbert-base-embeddings (SBERT-style)
Outputs:
  - Counts, averages, medians
  - Percentiles
  - % of abstracts over 256 / 384 / 512 / 768 tokens
  - Top-N longest abstracts (by tokens)
"""

import argparse
import sqlite3
import statistics
from typing import List, Tuple

from transformers import AutoTokenizer


def fetch_rows(db_path: str, where: str | None, limit: int | None) -> List[Tuple[str, str, str]]:
    sql = "SELECT pmid, title, abstract FROM articles"
    params = []
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY pmid"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    conn = sqlite3.connect(db_path)
    cur = conn.execute(sql, params)
    rows = cur.fetchall()
    conn.close()
    return rows


def describe(values: List[int], label: str, cutoffs: List[int] | None = None):
    if not values:
        print(f"{label}: no data\n")
        return

    n = len(values)
    avg = sum(values) / n
    p50 = statistics.median(values)
    def pct(p):  # p in [0,100]
        k = max(0, min(n - 1, round((p / 100.0) * (n - 1))))
        return sorted(values)[k]

    p75 = pct(75)
    p90 = pct(90)
    p95 = pct(95)
    p99 = pct(99)
    mx  = max(values)

    print(f"{label}:")
    print(f"  n={n}")
    print(f"  mean={avg:.1f} | median(P50)={p50} | P75={p75} | P90={p90} | P95={p95} | P99={p99} | max={mx}")

    if cutoffs:
        values_sorted = sorted(values)
        for c in cutoffs:
            # % strictly greater than cutoff
            over = sum(1 for v in values_sorted if v > c)
            print(f"  > {c:>3} tokens: {over} ({(over/n)*100:.1f}%)")
    print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="user_data.db", help="Path to SQLite DB")
    ap.add_argument("--where", default="abstract IS NOT NULL AND length(trim(abstract)) > 0",
                    help='SQL WHERE clause to filter rows (default: only non-empty abstracts)')
    ap.add_argument("--limit", type=int, default=None, help="Limit number of rows (debugging)")
    ap.add_argument("--model", default="NeuML/pubmedbert-base-embeddings",
                    help="HF tokenizer model name")
    ap.add_argument("--topn", type=int, default=5, help="Show top-N longest abstracts")
    args = ap.parse_args()

    print(f"[INFO] DB={args.db} | where={args.where!r} | model={args.model} | limit={args.limit or 'ALL'}")

    tokenizer = AutoTokenizer.from_pretrained(args.model)

    rows = fetch_rows(args.db, args.where, args.limit)
    print(f"[INFO] Loaded {len(rows)} rows")

    title_lens: List[int] = []
    abstr_lens: List[int] = []
    longest: List[Tuple[int, str, str]] = []  # (tokens, pmid, title)

    # We want *true* token counts (no truncation)
    for pmid, title, abstract in rows:
        t_text = (title or "").strip()
        a_text = (abstract or "").strip()

        # Note: encode without truncation to get full length
        t_len = len(tokenizer.encode(t_text, add_special_tokens=True, truncation=False))
        a_len = len(tokenizer.encode(a_text, add_special_tokens=True, truncation=False))

        title_lens.append(t_len)
        abstr_lens.append(a_len)
        longest.append((a_len, pmid, t_text))

    describe(title_lens, "Title token lengths", cutoffs=[32, 48, 64, 96])
    describe(abstr_lens, "Abstract token lengths", cutoffs=[256, 384, 512, 768, 1024])

    # Top-N longest abstracts
    longest.sort(reverse=True)
    print(f"Top {min(args.topn, len(longest))} longest abstracts:")
    for i, (tok, pmid, title) in enumerate(longest[: args.topn], 1):
        # keep title short in the log
        short_title = (title[:120] + "…") if len(title) > 120 else title
        print(f"  {i:>2}. {tok:>4} tokens | PMID {pmid} | {short_title}")


if __name__ == "__main__":
    main()