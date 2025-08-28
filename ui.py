# ui.py
import os, time, json, csv, requests, streamlit as st
from dotenv import load_dotenv
load_dotenv()

# ---- Config ----
DEFAULT_API_BASE = os.getenv("API_BASE", "http://127.0.0.1:5000")
PROFILE_PATH = "profile.json"
USER_ID = os.getenv("USER_ID", "demo")  # simple user identity for local testing

st.set_page_config(page_title="brev.md — Radiology Search", layout="wide")
st.title("🔎 brev.md — Radiology Search & Summaries")
st.caption(f"UI BUILD: {time.strftime('%Y-%m-%d %H:%M:%S')} • FILE: {__file__}")

# ---- Session state bootstrap ----
if "api_base" not in st.session_state:
    st.session_state.api_base = DEFAULT_API_BASE

if "profile" not in st.session_state:
    if os.path.exists(PROFILE_PATH):
        try:
            st.session_state.profile = json.load(open(PROFILE_PATH))
        except Exception:
            st.session_state.profile = {}
    if "profile" not in st.session_state:
        st.session_state.profile = {
            "specialty": "MSK radiology",
            "subinterests": [],
            "practice": "Academic",
            "evidence_weights": {
                "Guideline": 3,
                "Meta-Analysis": 2,
                "Systematic Review": 2,
                "Randomized Controlled Trial": 1,
            },
            "recency_half_life_days": 180,
        }

if "results" not in st.session_state:
    st.session_state.results = []
if "expanded_pmids" not in st.session_state:
    st.session_state.expanded_pmids = set()
if "last_query" not in st.session_state:
    st.session_state.last_query = ""
if "explain" not in st.session_state:
    st.session_state.explain = False
if "saved_cache" not in st.session_state:
    st.session_state.saved_cache = []

# ---- Sidebar: API base + actions ----
with st.sidebar:
    st.subheader("Settings")
    st.session_state.api_base = st.text_input("API Base", value=st.session_state.api_base)
    st.session_state.explain = st.toggle("Explain ranking", value=st.session_state.explain, help="Show detailed scoring per result")
    colA, colB = st.columns(2)
    if colA.button("Ping API"):
        try:
            r = requests.get(f"{st.session_state.api_base}/health", timeout=5)
            st.success(r.json())
        except Exception as e:
            st.error(f"Health failed: {e}")
    if colB.button("Save Profile"):
        try:
            with open(PROFILE_PATH, "w") as f:
                json.dump(st.session_state.profile, f, indent=2)
            st.success("Profile saved")
        except Exception as e:
            st.error(f"Save failed: {e}")

# ---- Tabs ----
tab_search, tab_onboard, tab_saved = st.tabs(["🔎 Search", "🧭 Onboarding", "⭐ Saved"])

# =========================
# Tab: Onboarding
# =========================
with tab_onboard:
    st.subheader("Tell us what you care about (60 seconds)")
    c1, c2 = st.columns(2)

    with c1:
        st.session_state.profile["specialty"] = st.selectbox(
            "Primary subspecialty",
            ["MSK radiology", "Diagnostic neuroradiology", "Interventional neuroradiology"],
            index=["MSK radiology","Diagnostic neuroradiology","Interventional neuroradiology"].index(
                st.session_state.profile.get("specialty", "MSK radiology")
            ),
        )
        st.session_state.profile["practice"] = st.selectbox(
            "Practice setting",
            ["Academic", "Community hospital", "Private practice"],
            index=["Academic","Community hospital","Private practice"].index(
                st.session_state.profile.get("practice", "Academic")
            ),
        )
        st.session_state.profile["recency_half_life_days"] = st.slider(
            "Recency half-life (days)", 30, 365, int(st.session_state.profile.get("recency_half_life_days", 180))
        )

    with c2:
        options = {
            "MSK radiology": [
                "Rotator cuff","Cartilage","Bone tumors","Arthritis","Sports injury","Foot & ankle","Meniscus","ACL"
            ],
            "Diagnostic neuroradiology": [
                "Stroke","Demyelination","Brain tumors","Epilepsy","Spine","Infection","Multiple sclerosis","Glioma"
            ],
            "Interventional neuroradiology": [
                "Aneurysm","Flow diverter","Stent retriever","Thrombectomy","AVM","Dural fistula","Carotid stent"
            ],
        }
        spec = st.session_state.profile["specialty"]
        prior = st.session_state.profile.get("subinterests", [])
        st.session_state.profile["subinterests"] = st.multiselect(
            "Pick a few focus areas",
            options[spec],
            default=[x for x in prior if x in options[spec]],
        )

        st.markdown("**Evidence preference** (higher → shown earlier)")
        ew = st.session_state.profile.get("evidence_weights", {})
        st.session_state.profile["evidence_weights"] = {
            "Guideline": st.slider("Guideline", 0, 5, int(ew.get("Guideline", 3))),
            "Meta-Analysis": st.slider("Meta-analysis", 0, 5, int(ew.get("Meta-Analysis", 2))),
            "Systematic Review": st.slider("Systematic Review", 0, 5, int(ew.get("Systematic Review", 2))),
            "Randomized Controlled Trial": st.slider("Randomized Controlled Trial", 0, 5, int(ew.get("Randomized Controlled Trial", 1))),
        }

    st.info("Tip: Click **Save Profile** in the sidebar to persist your preferences.")
    st.markdown("---")
    st.json(st.session_state.profile)

# =========================
# Helpers: API calls
# =========================
def api_get(path, params=None):
    return requests.get(
        f"{st.session_state.api_base}{path}",
        params=params,
        headers={"X-User": USER_ID},
        timeout=60
    )

def api_post(path, json_body):
    return requests.post(
        f"{st.session_state.api_base}{path}",
        json=json_body,
        headers={"X-User": USER_ID, "Content-Type": "application/json"},
        timeout=60
    )

def api_delete(path, params=None):
    return requests.delete(
        f"{st.session_state.api_base}{path}",
        params=params,
        headers={"X-User": USER_ID},
        timeout=60
    )

# =========================
# Tab: Saved
# =========================
with tab_saved:
    st.subheader("Saved Summaries")
    if st.button("Refresh saved"):
        try:
            r = api_get("/saved")
            r.raise_for_status()
            st.session_state.saved_cache = r.json().get("items", [])
        except Exception as e:
            st.error(f"Failed to load saved: {e}")

    # autoload once
    if not st.session_state.saved_cache:
        try:
            r = api_get("/saved")
            r.raise_for_status()
            st.session_state.saved_cache = r.json().get("items", [])
        except Exception as e:
            st.warning("No saved items yet.")

    if not st.session_state.saved_cache:
        st.info("No saved summaries yet.")
    else:
        for it in st.session_state.saved_cache:
            pmid = it.get("pmid","")
            title = it.get("title") or "(no title)"
            takeaway = it.get("takeaway_md") or ""
            summary = it.get("summary_md") or ""
            ts = it.get("ts") or "—"

            with st.container(border=True):
                st.markdown(f"### {title}")
                st.caption(f"PMID: {pmid} • Saved: {ts}")

                if takeaway:
                    st.markdown(
                        f"""
<div style="padding:10px;border-left:6px solid #fb923c;background:#fff7ed;border-radius:6px;margin:8px 0;">
  <strong>Takeaway:</strong> {takeaway}
</div>
""",
                        unsafe_allow_html=True,
                    )
                if summary:
                    st.markdown(summary, unsafe_allow_html=True)

                if st.button("Unsave", key=f"unsave_{pmid}"):
                    try:
                        rr = api_delete(f"/saved/{pmid}")
                        rr.raise_for_status()
                        st.success("Removed from saved.")
                        # Update local cache
                        st.session_state.saved_cache = [x for x in st.session_state.saved_cache if x.get("pmid") != pmid]
                    except Exception as e:
                        st.error(f"Unsave failed: {e}")

# =========================
# Tab: Search
# =========================
with tab_search:
    st.subheader("Semantic Search")
    q = st.text_input("Query", placeholder="e.g., aneurysm flow diverter, cervical spine MRI")
    k = st.slider("Results", 1, 10, 5)
    run = st.button("Search")

    def log_event(event_type: str, pmid: str, query: str):
        try:
            with open("events.csv", "a") as f:
                csv.writer(f).writerow([int(time.time()), event_type, pmid, query])
        except Exception:
            pass

    def chips(items, label=None):
        if not items: return
        if label:
            st.markdown(f"**{label}:** " + "  ".join([f"`{t}`" for t in items]))
        else:
            st.markdown("  ".join([f"`{t}`" for t in items]))

    if run and q.strip():
        with st.spinner("Retrieving…"):
            try:
                prof = st.session_state.profile
                params = {
                    "q": q.strip(),
                    "k": k,
                    "specialty": prof.get("specialty"),
                    "practice": prof.get("practice"),
                    "interests": ",".join(prof.get("subinterests", [])),
                    "half_life": int(prof.get("recency_half_life_days", 180)),
                    "ew": json.dumps(prof.get("evidence_weights", {})),
                    "explain": "1" if st.session_state.explain else "0",
                }
                r = api_get("/search", params=params)
                r.raise_for_status()
                st.session_state.results = r.json().get("results", [])
                st.session_state.last_query = q.strip()
                st.session_state.expanded_pmids.clear()
            except Exception as e:
                st.error(f"Search failed: {e}")
                st.stop()

    if not st.session_state.results:
        st.write("Enter a query and hit **Search**.")
        st.stop()

    for i, m in enumerate(st.session_state.results, 1):
        pmid = m.get("pmid", "")
        title = m.get("title") or "(no title)"
        journal = m.get("journal") or "—"
        pub_date = m.get("pub_date") or "—"
        types = m.get("article_types", []) or []
        mesh = m.get("mesh_terms", []) or []
        base_score = m.get("score", 0)
        personal_score = m.get("personal_score")

        with st.container(border=True):
            st.markdown(f"### {i}. {title}")
            c1, c2, c3, c4 = st.columns([3, 2, 2, 1])
            c1.write(f"**Journal:** {journal}")
            c2.write(f"**Date:** {pub_date}")
            c3.write(f"**PMID:** {pmid}")
            if personal_score is not None and st.session_state.explain:
                c4.write(f"**Score:** {round(personal_score,3)} (personal)")
            else:
                c4.write(f"**Score:** {round(base_score,3) if isinstance(base_score,(float,int)) else '—'}")

            chips(types, "Type")
            if mesh:
                with st.expander("MeSH terms", expanded=False):
                    chips(mesh)

            # Explain ranking panel (if requested and available)
            if st.session_state.explain and m.get("explain"):
                ex = m["explain"]
                with st.expander("Explain ranking", expanded=False):
                    st.markdown("**Components**")
                    st.markdown(f"- Base ANN score: **{round(ex.get('base_score', 0.0), 4)}**")

                    ev = ex.get("evidence", {})
                    st.markdown(
                        f"- Evidence boost: matched={ev.get('matched_types', [])} • "
                        f"weight_max={ev.get('user_weight_max', 0)} × scale={ev.get('scale', 0.25)} "
                        f"→ **+{round(ev.get('scaled_boost', 0.0), 4)}**"
                    )

                    it = ex.get("interests", {})
                    st.markdown(
                        f"- Interest boost: hits={it.get('hits', 0)} @ {it.get('per_hit_boost', 0.2)}/hit "
                        f"(matched={it.get('matched_interests', [])}) "
                        f"→ **+{round(it.get('scaled_boost', 0.0), 4)}**"
                    )

                    sp = ex.get("specialty", {})
                    st.markdown(
                        f"- Specialty boost: specialty={sp.get('specialty','')} "
                        f"hint_match={sp.get('matched_hint')} "
                        f"→ **+{round(sp.get('scaled_boost', 0.0), 4)}**"
                    )

                    rc = ex.get("recency", {})
                    st.markdown(
                        f"- Recency boost: days_since_pub={rc.get('days_since_pub')} • "
                        f"half_life_days={rc.get('half_life_days')} • decay={round(rc.get('decay',0.0),4)} "
                        f"× max={rc.get('max_boost',0.5)} → **+{round(rc.get('scaled_boost',0.0),4)}**"
                    )

                    st.markdown(f"**Final personal score:** {round(ex.get('final_personal_score', 0.0), 4)}")

            # Buttons and summary
            b1, b2, b3, b4, _ = st.columns([1,1,1,1,6])
            show = pmid in st.session_state.expanded_pmids
            if b1.button(("Hide Summary" if show else "Summarise"), key=f"summ_btn_{pmid}"):
                if show:
                    st.session_state.expanded_pmids.discard(pmid)
                else:
                    st.session_state.expanded_pmids.add(pmid)
                    try:
                        with open("events.csv", "a") as f:
                            csv.writer(f).writerow([int(time.time()), "summary_click", pmid, st.session_state.last_query])
                    except Exception:
                        pass

            # Placeholders for feedback/save (we need summary content to save)
            like_clicked = b2.button("👍 Like", key=f"like_{pmid}")
            dislike_clicked = b3.button("👎 Dislike", key=f"dislike_{pmid}")
            save_clicked = b4.button("⭐ Save", key=f"save_{pmid}")

            if pmid in st.session_state.expanded_pmids:
                with st.spinner("Summarising…"):
                    try:
                        s = requests.get(
                            f"{st.session_state.api_base}/summarise",
                            params={"pmid": pmid},
                            headers={"X-User": USER_ID},
                            timeout=120
                        )
                        s.raise_for_status()
                        js = s.json()

                        takeaway = (js.get("takeaway_md") or "").strip()
                        summary  = (js.get("summary_md") or js.get("summary") or "").strip()

                        # Takeaway banner with <mark> highlight
                        if takeaway:
                            st.markdown(
                                f"""
<div style="padding:10px;border-left:6px solid #7c3aed;background:#f5f3ff;border-radius:6px;margin:8px 0;">
  <strong>Takeaway:</strong> {takeaway}
</div>
""",
                                unsafe_allow_html=True,
                            )

                        if summary:
                            st.markdown(summary, unsafe_allow_html=True)
                        else:
                            st.info("No summary returned.")
                        st.caption(f"PMID: {pmid}")

                        # Now wire up feedback/save with real calls (we have content)
                        if like_clicked:
                            try:
                                r = api_post("/feedback", {"pmid": pmid, "action": "like", "query": st.session_state.last_query})
                                r.raise_for_status()
                                st.success("Liked.")
                            except Exception as e:
                                st.error(f"Like failed: {e}")
                        if dislike_clicked:
                            try:
                                r = api_post("/feedback", {"pmid": pmid, "action": "dislike", "query": st.session_state.last_query})
                                r.raise_for_status()
                                st.success("Disliked.")
                            except Exception as e:
                                st.error(f"Dislike failed: {e}")
                        if save_clicked:
                            try:
                                r = api_post("/save_summary", {"pmid": pmid, "takeaway_md": takeaway, "summary_md": summary})
                                r.raise_for_status()
                                st.success("Saved.")
                            except Exception as e:
                                st.error(f"Save failed: {e}")

                    except Exception as e:
                        st.error(f"Summarisation failed: {e}")
