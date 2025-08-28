# reset_pinecone_vectors.py
import os, time
from dotenv import load_dotenv
from pinecone import Pinecone

load_dotenv()
INDEX = os.getenv("PINECONE_INDEX", "radiology-articles-768")
NS     = os.getenv("PINECONE_NAMESPACE", "")  # "" = default

pc = Pinecone(api_key=os.environ["PINECONE_API_KEY"])
idx = pc.Index(INDEX)

# Delete everything in a namespace (or whole index if NS == "" and you pass delete_all=True)
print(f"[WARN] Deleting ALL vectors in index='{INDEX}' namespace='{NS or '<default>'}' …")
idx.delete(delete_all=True, namespace=NS)   # ⚠ irreversible
print("[DONE] Namespace cleared.")