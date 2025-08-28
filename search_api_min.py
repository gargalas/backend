# search_api_min.py
import os
import traceback
from dotenv import load_dotenv
from flask import Flask, request, jsonify
from pinecone import Pinecone

load_dotenv()
PINECONE_API_KEY = os.getenv("PINECONE_API_KEY")
PINECONE_INDEX   = os.getenv("PINECONE_INDEX")

if not PINECONE_API_KEY or not PINECONE_INDEX:
    raise SystemExit("Set PINECONE_API_KEY and PINECONE_INDEX in .env")

pc = Pinecone(api_key=PINECONE_API_KEY)
index = pc.Index(PINECONE_INDEX)

app = Flask(__name__)

@app.get("/health")
def health():
    return jsonify({"status": "ok", "index": PINECONE_INDEX})

@app.get("/debug/pmid")
def debug_pmid():
    pmid = (request.args.get("pmid") or "").strip()
    if not pmid:
        return jsonify({"error": "missing pmid"}), 400
    try:
        fetched = index.fetch(ids=[pmid])  # v5 returns FetchResponse
        vectors = getattr(fetched, "vectors", None)
        if vectors is None and hasattr(fetched, "to_dict"):
            vectors = fetched.to_dict().get("vectors", {})
        if not isinstance(vectors, dict):
            return jsonify({"error": "unexpected fetch response", "repr": repr(fetched)}), 500

        vec = vectors.get(pmid)
        if not vec:
            return jsonify({"pmid": pmid, "present": False})

        # vec is a Vector object in v5, but support dict too
        md = getattr(vec, "metadata", None)
        if md is None and isinstance(vec, dict):
            md = vec.get("metadata")
        if not isinstance(md, dict):
            md = {}

        return jsonify({
            "pmid": pmid,
            "present": True,
            "title_len": len(md.get("title") or ""),
            "abstract_len": len(md.get("abstract") or ""),
            "journal": md.get("journal") or "",
            "pub_date": md.get("pub_date") or "",
            "article_types": md.get("article_types") or [],
        })
    except Exception as e:
        app.logger.error("DEBUG ERROR: %s\n%s", e, traceback.format_exc())
        return jsonify({"error": str(e), "trace": traceback.format_exc()}), 500

if __name__ == "__main__":
    print(f"[BOOT] Using index: {PINECONE_INDEX}")
    app.run(host="127.0.0.1", port=5000, debug=True)
