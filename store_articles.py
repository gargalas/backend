import xmltodict
from google.cloud import firestore
from datetime import datetime, timezone
import os
from dotenv import load_dotenv

# Load .env so GOOGLE_APPLICATION_CREDENTIALS is picked up
load_dotenv()

def _to_text(v):
    """Convert PubMed XML values (str/dict/list) to a clean string."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        if "#text" in v and isinstance(v["#text"], str):
            return v["#text"].strip()
        return " ".join(_to_text(x) for x in v.values() if x).strip()
    if isinstance(v, list):
        return " ".join(_to_text(x) for x in v if x).strip()
    return str(v).strip()

def _extract_abstract(art):
    abs_node = art["MedlineCitation"]["Article"].get("Abstract")
    if not abs_node:
        return ""
    text = abs_node.get("AbstractText", "")
    if isinstance(text, list):
        parts = []
        for t in text:
            if isinstance(t, dict):
                parts.append(_to_text(t.get("#text") or t))
            else:
                parts.append(_to_text(t))
        return "\n".join([p for p in parts if p]).strip()
    return _to_text(text)

def _extract_types(art):
    pub_types = art["MedlineCitation"]["Article"].get("PublicationTypeList", {})
    items = pub_types.get("PublicationType", [])
    if isinstance(items, dict):
        items = [items]
    out = []
    for it in items:
        out.append(_to_text(it))
    return [t for t in out if t]

def _extract_mesh(art):
    mesh = art["MedlineCitation"].get("MeshHeadingList", {})
    items = mesh.get("MeshHeading", [])
    if isinstance(items, dict):
        items = [items]
    terms = []
    for it in items:
        if isinstance(it, dict):
            d = it.get("DescriptorName")
            terms.append(_to_text(d))
    return [m for m in terms if m]

def main():
    db = firestore.Client()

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

        pub_date = article.get("Journal", {}).get("JournalIssue", {}).get("PubDate", {})
        year  = _to_text(pub_date.get("Year") or pub_date.get("MedlineDate") or "")
        month = _to_text(pub_date.get("Month", ""))
        day   = _to_text(pub_date.get("Day", ""))
        pub_date_str = " ".join([x for x in [year, month, day] if x]).strip()

        abstract   = _extract_abstract(art)
        pub_types  = _extract_types(art)
        mesh_terms = _extract_mesh(art)

        doc = {
            "pmid": pmid,
            "title": title,
            "abstract": abstract,
            "journal": journal,
            "pub_date": pub_date_str,
            "article_types": pub_types,
            "mesh_terms": mesh_terms,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        db.collection("articles").document(pmid).set(doc, merge=True)
        saved += 1

    print(f"Stored/updated {saved} articles in Firestore.")

if __name__ == "__main__":
    main()
