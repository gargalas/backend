# concepts_normalize.py
import re
from typing import Iterable, List, Tuple, Dict

# Deterministic slugify: lower, alnum→keep, others→hyphen, collapse hyphens
_slug_re = re.compile(r"[^a-z0-9]+")
def to_slug(s: str) -> str:
    s = (s or "").strip().lower()
    s = _slug_re.sub("-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s

# Aliases: UI labels → canonical concept slugs used in `article_concepts.concept`
# Add to this map as you expand the frontend tags.
ALIASES: Dict[str, str] = {
    # Interventional neuroradiology
    "Flow diverter (FD)": "flow-diverter",
    "Intrasaccular devices (WEB/MED)": "intrasaccular-devices",
    "Coil embolization": "coil-embolization",
    "Stent-assisted coiling": "stent-assisted-coiling",
    "Balloon-assisted coiling": "balloon-assisted-coiling",
    "Wide-neck aneurysms": "wide-neck-aneurysm",
    "Blister aneurysms": "blister-aneurysm",
    "Ruptured aneurysm workflows": "ruptured-aneurysm-workflow",
    "Antiplatelet strategies (DAPT/monotherapy)": "antiplatelet-strategy",

    "Mechanical thrombectomy (MT)": "mechanical-thrombectomy",
    "Rescue stenting": "rescue-stenting",
    "Tandem lesions": "tandem-lesions",
    "Distal/medium vessel occlusion (DMVO)": "dmvo",
    "Bridging IVT vs direct MT": "bridging-ivt-vs-direct-mt",
    "First-pass effect": "first-pass-effect",

    "Brain AVM embolization (Onyx/PHIL/EVOH)": "brain-avm-embolization",
    "Dural AVF classification & treatment": "dural-avf",
    "Spinal AV shunts": "spinal-av-shunt",
    "Venous hypertension management": "venous-hypertension",

    "Carotid stenting (CAS)": "carotid-stenting",
    "Intracranial atherosclerotic disease (ICAS) stenting": "icas-stenting",
    "TICI/TIMI & perfusion imaging": "tici-timi-perfusion",

    "Perforation & hemorrhage management": "intraprocedural-hemorrhage",
    "Vasospasm treatment (IA verapamil/nicardipine)": "cerebral-vasospasm-treatment",
    "Thromboembolic complications": "thromboembolic-complication",
    "Access strategies (radial vs femoral)": "radial-vs-femoral-access",
    "Heparinization protocols": "heparinization",
    "Reversal agents": "reversal-agents",

    "Detachable-tip microcatheters": "detachable-tip-microcatheter",
    "Aspiration catheters": "aspiration-catheter",
    "Stentrievers": "stentriever",
    "Dual-lumen balloons": "dual-lumen-balloon",
    "3D roadmapping / cone-beam CT": "cone-beam-ct",

    "Posterior circulation interventions": "posterior-circulation-intervention",
    "Distal ACA/MCA/PCA strategies": "distal-aca-mca-pca",

    "Hunt-Hess/Fisher scales": "hunt-hess-fisher",
    "mRS outcomes": "mrs-outcome",
    "Core–penumbra selection (CTP/MR perfusion)": "core-penumbra-selection",

    # Diagnostic neuroradiology
    "Acute stroke imaging (NCCT/CTA/CTP)": "acute-stroke-imaging",
    "Posterior circulation stroke": "posterior-circulation-stroke",
    "Large vessel occlusion (LVO) signs": "lvo-signs",
    "Hemorrhage (ICH/SAH) patterns": "hemorrhage-patterns",
    "Vasculitis & RCVS": "vasculitis-rcvs",
    "Dural AVF diagnosis": "dural-avf",

    "Glioma grading & molecular markers": "glioma-grading",
    "Perfusion MRI (rCBV/DSC/ASL)": "mri-perfusion",
    "MR spectroscopy": "mr-spectroscopy",
    "Treatment response vs pseudoprogression": "pseudoprogression",
    "Metastases patterns": "metastasis-patterns",

    "Abscess vs necrotic tumor": "abscess-vs-necrosis",
    "TB/fungal CNS disease": "cns-infection",
    "Multiple sclerosis (McDonald criteria)": "multiple-sclerosis",
    "ADEM/MOG spectrum": "adem-mog",

    "Mesial temporal sclerosis": "mesial-temporal-sclerosis",
    "Cortical dysplasia": "cortical-dysplasia",
    "Pre-surgical mapping (fMRI/DTI)": "presurgical-mapping",

    "Degenerative spine (Modic/disc)": "degenerative-spine",
    "Spinal infection vs neoplasm": "spinal-infection-vs-neoplasm",
    "CSF leaks & SIH": "csf-leak-sih",
    "Spinal vascular shunts": "spinal-vascular-shunt",

    "Sinonasal tumors": "sinonasal-tumor",
    "Perineural spread": "perineural-spread",
    "Temporal bone pathology": "temporal-bone",
    "Orbits & sellar region": "orbit-sellar",

    "Posterior fossa malformations": "posterior-fossa-malformation",
    "Neonatal hypoxic-ischemic injury": "neonatal-hie",

    "SWI & microbleeds": "swi-microbleeds",
    "DTI tractography": "dti-tractography",
    "Arterial spin labeling": "asl",
    "Vessel wall MRI": "vessel-wall-mri",
    "CT perfusion pitfalls": "ct-perfusion-pitfalls",

    # MSK radiology
    "Rotator cuff tears (partial/full-thickness)": "rotator-cuff-tear",
    "Subscapularis & biceps pulley": "subscapularis-biceps-pulley",
    "Labral variants & tears": "labral-tear",
    "Adhesive capsulitis": "adhesive-capsulitis",

    "Meniscal tears/roots/ramp lesions": "meniscal-tear",
    "ACL/PCL injury": "acl-pcl-injury",
    "Chondral & osteochondral lesions": "osteochondral-lesion",
    "Patellofemoral instability": "patellofemoral-instability",

    "Femoroacetabular impingement (FAI)": "fai",
    "Labral tears & CAM/Pincer": "hip-labral-tear",
    "Avascular necrosis": "avascular-necrosis",

    "Tendon pathology (PTT/ATFL/Achilles)": "ankle-tendon-pathology",
    "Lisfranc & midfoot injuries": "lisfranc-injury",
    "Plantar plate tears": "plantar-plate-tear",

    "Enthesitis & seronegative arthropathy": "enthesitis",
    "Tendinopathy vs tear": "tendinopathy",

    "Muscle strain/contusion & return-to-play": "muscle-strain",
    "Stress fractures": "stress-fracture",

    "Osteoarthritis & grading": "osteoarthritis",
    "Rheumatoid & seronegative arthritis": "inflammatory-arthritis",
    "CPPD/Crystalline arthropathies": "cppd",

    "Bone tumors (Enneking/Lodwick)": "bone-tumor",
    "Soft tissue sarcomas": "soft-tissue-sarcoma",
    "Osteomyelitis & septic arthritis": "osteomyelitis",

    "MSK ultrasound-guided injections": "msk-us-injection",
    "Barbotage & calcific tendinitis": "calcific-tendinitis-barbotage",
    "Biopsy techniques": "msk-biopsy",

    "MR neurography": "mr-neurography",
    "Cartilage mapping (T2/T1ρ)": "cartilage-mapping",
    "Dual-energy CT in MSK": "dect-msk",
    "Radiomics & AI in MSK": "radiomics-ai-msk",
}

def normalize_topics(labels: Iterable[str]) -> Tuple[List[str], List[str]]:
    """
    Map UI labels -> canonical slugs.
    1) Exact-match alias first
    2) Otherwise slugify the label (fallback)
    Returns (slugs, unknown_labels_not_in_aliases)
    """
    slugs: List[str] = []
    unknown: List[str] = []
    for raw in labels or []:
        label = (raw or "").strip()
        if not label:
            continue
        if label in ALIASES:
            slugs.append(ALIASES[label])
        else:
            # Fallback: deterministic slug from the label itself
            slug = to_slug(label)
            slugs.append(slug)
            unknown.append(label)
    # de-duplicate, preserve order
    seen = set()
    slugs = [s for s in slugs if not (s in seen or seen.add(s))]
    return slugs, unknown