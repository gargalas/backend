#!/usr/bin/env python3
"""
Clear all vectors from the configured Pinecone index.

WARNING: This deletes everything in the index.

Env:
  PINECONE_API_KEY
  PINECONE_INDEX      (e.g., radiology-articles-768)
"""

import os
from dotenv import load_dotenv
from pinecone import Pinecone

load_dotenv()

API_KEY = os.getenv("PINECONE_API_KEY")
INDEX   = os.getenv("PINECONE_INDEX")

if not API_KEY or not INDEX:
    raise SystemExit("Set PINECONE_API_KEY and PINECONE_INDEX in .env")

pc = Pinecone(api_key=API_KEY)
ix = pc.Index(INDEX)

# Pinecone v5 supports deleting all vectors via a special call.
# Some client versions use: ix.delete(delete_all=True)
# If your client errors on delete_all, fall back to deleting by a wide filter.
try:
    print(f"[WARN] Deleting ALL vectors from index '{INDEX}' …")
    ix.delete(delete_all=True)   # preferred in v5
    print("[OK] Index cleared.")
except TypeError:
    print("[INFO] Client does not support delete_all=True; trying filter-based delete …")
    ix.delete(filter={})  # deletes all when filter is empty in v5
    print("[OK] Index cleared via filter={}.")
