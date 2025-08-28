"""
Editable concept catalogs and default weights.

Types (must match populate_concepts.py expectations):
- device     → specific implants/instruments/brands
- procedure  → actions/modalities/protocols
- topic      → diseases, anatomy, physiology, complications, scores

Tip: Keep keys (left side) as your canonical display names.
      Add as many synonyms as you like in the lists.
"""

# ---- Weights you can tune ----
DEFAULT_WEIGHTS = {
    "mesh": 1.0,       # MeSH is highest confidence
    "device": 0.7,     # devices are highly specific
    "procedure": 0.6,  # modalities / actions
    "topic": 0.5,      # conditions / anatomy / findings
}

# ======================================================================================
# DEVICES — Interventional neuroradiology (plus a few MSK/IR devices that appear)
# ======================================================================================
DEVICE_KEYWORDS = {
    # Flow diverters / intrasaccular / adjuncts
    "Flow Diverter": [
        "flow diverter", "flow-diverter", "pipeline embolization device",
        "ped", "ped shield", "surpass", "surpass streamlines", "silk",
        "silk vista", "silk vista baby", "derivo", "p64", "p48", "fredi",
        "foetin? flow diverter"  # permissive misspellings
    ],
    "WEB Device": [
        "web device", "woven endobridge", "web aneurysm device", "web embolization"
    ],
    "Contour / Luna Intrasaccular": [
        "contour device", "luna aes", "luna aneurysm embolization system"
    ],
    "Stent Retriever": [
        "stent retriever", "solitaire", "trevo", "embrace", "catch", "revive", "embotrap",
        "tigertriever", "aperio", "neurontm", "neurontm max"
    ],
    "Aspiration Catheter": [
        "aspiration catheter", "areo", "react", "ace68", "ace64", "neuronavien", "sofia",
        "large-bore catheter", "traxcess", "neurax"
    ],
    "Balloon Guide Catheter": [
        "balloon guide catheter", "bgc", "cflow", "flowgate", "mo.ma", "guardian"
    ],
    "Neurovascular Stent": [
        "neurovascular stent", "lvis", "lvis jr", "neuroform", "enterprise stent",
        "atlas stent", "acclino", "leo stent"
    ],
    "Aneurysm Coils": [
        "aneurysm coil", "detachable coils", "hydrocoil", "target coil", "microplex",
        "computrac", "axium coil"
    ],
    "Liquid Embolic Agent": [
        "onyx", "onyx 18", "onyx 34", "squid", "phm ink", "nbca", "glue embolization",
        "hibs", "phil", "precipitating hydrophobic injectable liquid"
    ],
    "Flow Arrest / Protection": [
        "proximal flow arrest", "distal protection device", "filter wire", "mo.ma device"
    ],
    "Carotid Stent": [
        "carotid stent", "xact stent", "precise stent", "roadsaver", "cguard", "wallstent"
    ],
    "VP Shunt / ETV Tools": [
        "ventriculoperitoneal shunt", "vp shunt", "etv", "third ventriculostomy kit"
    ],
    # MSK / IR devices (common in literature)
    "Bone Biopsy Needle": [
        "bone biopsy needle", "jamshidi", "tandem trocar", "coaxial biopsy needle"
    ],
    "RF Ablation Probe": [
        "rf ablation probe", "radiofrequency ablation probe", "cool-tip", "starburst"
    ],
    "Cryoablation Probe": [
        "cryoablation probe", "argon cryoablation", "iceRod", "ice-ball ablation"
    ],
}

# ======================================================================================
# PROCEDURES — diagnostic & interventional actions (modalities, protocols, interventions)
# ======================================================================================
PROCEDURE_KEYWORDS = {
    # Endovascular cerebrovascular
    "Mechanical Thrombectomy": [
        "mechanical thrombectomy", "thrombectomy", "mt", "endovascular thrombectomy"
    ],
    "Coil Embolization": [
        "coil embolization", "aneurysm coiling", "endovascular coiling"
    ],
    "Stent-Assisted Coiling": [
        "stent assisted coiling", "sac", "stent-assisted coiling"
    ],
    "Flow Diversion": [
        "flow diversion", "flow-diversion", "flow diverter placement"
    ],
    "Balloon Angioplasty": [
        "balloon angioplasty", "percutaneous transluminal angioplasty", "pta"
    ],
    "Carotid Artery Stenting": [
        "carotid artery stenting", "cas", "tcar", "transcarotid artery revascularization"
    ],
    "AVM/AVF Embolization": [
        "avm embolization", "avf embolization", "dural avf embolization",
        "dural fistula embolization"
    ],
    "Venous Sinus Stenting": [
        "venous sinus stenting", "transverse sinus stenting", "idiopathic intracranial hypertension stenting"
    ],
    "Parent Vessel Occlusion": [
        "parent vessel occlusion", "pvo", "balloon test occlusion"
    ],

    # Diagnostic neuroradiology — modalities / protocols
    "Non-Contrast CT Head": [
        "nchct", "non-contrast head ct", "ct head", "noncontrast head ct"
    ],
    "CT Angiography": [
        "cta", "ct angiography", "head and neck cta", "cervical cta"
    ],
    "CT Perfusion": [
        "ctp", "ct perfusion", "perfusion ct"
    ],
    "MR Angiography": [
        "mra", "mr angiography", "time-of-flight mra", "tof mra", "contrast-enhanced mra"
    ],
    "MRI Brain": [
        "mri brain", "brain mri", "t1", "t2", "flair", "dwi", "adc", "gre", "susceptibility", "swI", "mr spectroscopy"
    ],
    "Functional MRI": [
        "fmri", "functional mri", "resting-state fmri", "task-based fmri"
    ],
    "Diffusion Tensor Imaging": [
        "dti", "diffusion tensor imaging", "tractography"
    ],
    "Spine MRI": [
        "spine mri", "lumbar mri", "cervical spine mri", "thoracic spine mri"
    ],

    # Diagnostic radiology modalities (general)
    "Ultrasound": [
        "ultrasound", "sonography", "us", "doppler ultrasound", "duplex", "power doppler"
    ],
    "Contrast-Enhanced Ultrasound": [
        "ceus", "contrast enhanced ultrasound", "microbubble ultrasound"
    ],
    "Plain Radiograph": [
        "x-ray", "plain radiograph", "radiography", "ap lateral", "weight-bearing radiograph"
    ],
    "Computed Tomography": [
        "ct", "computed tomography", "multidetector ct", "mdct", "dual-energy ct", "spectral ct"
    ],
    "Magnetic Resonance Imaging": [
        "mri", "magnetic resonance imaging", "mr imaging"
    ],
    "PET-CT": [
        "pet-ct", "pet/ct", "fdg pet", "fdg pet-ct", "pet-ct imaging"
    ],
    "PET-MR": [
        "pet-mr", "pet/mr", "pet-mri"
    ],

    # MSK imaging & interventions
    "MSK MRI": [
        "msk mri", "knee mri", "shoulder mri", "hip mri", "wrist mri", "ankle mri"
    ],
    "Arthrography": [
        "arthrography", "mr arthrogram", "ct arthrogram", "fluoroscopic arthrogram"
    ],
    "Ultrasound-Guided Injection": [
        "ultrasound guided injection", "us-guided injection", "corticosteroid injection",
        "platelet-rich plasma injection", "prp injection", "hyaluronic acid injection", "viscosupplementation"
    ],
    "Bone Tumor Ablation": [
        "bone tumor ablation", "radiofrequency ablation of osteoid osteoma",
        "cryoablation of bone tumor"
    ],
    "Vertebroplasty / Kyphoplasty": [
        "vertebroplasty", "kyphoplasty", "cementoplasty"
    ],
}

# ======================================================================================
# TOPICS — diseases, anatomy, scores, complications (neuro + MSK + general)
# ======================================================================================
TOPIC_KEYWORDS = {
    # Cerebrovascular / Neuro
    "Aneurysm": [
        "aneurysm", "aneurysms", "intracranial aneurysm", "cerebral aneurysm", "berry aneurysm",
        "wide-neck aneurysm", "blister aneurysm", "bifurcation aneurysm", "giant aneurysm"
    ],
    "Subarachnoid Hemorrhage": [
        "subarachnoid hemorrhage", "sah", "aneurysmal sah", "hunt and hess"
    ],
    "Intracerebral Hemorrhage": [
        "intracerebral hemorrhage", "ich", "parenchymal hemorrhage", "deep hemorrhage", "lobar hemorrhage"
    ],
    "Ischemic Stroke": [
        "ischemic stroke", "ischaemic stroke", "acute ischemic stroke", "ais",
        "large vessel occlusion", "lvo", "m1 occlusion", "mca occlusion", "ica occlusion",
        "tici score", "alberta stroke program early ct score", "aspects"
    ],
    "Carotid Stenosis": [
        "carotid stenosis", "ica stenosis", "carotid disease", "nascet", "ecst"
    ],
    "AVM / dAVF": [
        "arteriovenous malformation", "avm", "spetzler-martin", "dural avf", "dural fistula", "borden classification",
        "cognard classification"
    ],
    "Cavernous Malformation": [
        "cavernous malformation", "cavernoma", "cerebral cavernous malformation", "ccm"
    ],
    "Moyamoya": [
        "moyamoya", "moyamoya disease", "moyamoya syndrome", "suzuki stage", "encephaloduroarteriosynangiosis", "edas"
    ],
    "Vasculitis / RCVS": [
        "central nervous system vasculitis", "cns vasculitis", "rcvs", "reversible cerebral vasoconstriction syndrome"
    ],
    "Carotid Dissection": [
        "carotid dissection", "vertebral artery dissection", "cervical artery dissection"
    ],
    "Idiopathic Intracranial Hypertension": [
        "idiopathic intracranial hypertension", "iih", "pseudotumor cerebri", "venous sinus stenosis"
    ],
    "Brain Tumors": [
        "glioma", "gbm", "glioblastoma", "astrocytoma", "oligodendroglioma", "meningioma",
        "pituitary adenoma", "craniopharyngioma", "medulloblastoma"
    ],
    "Demyelination": [
        "multiple sclerosis", "ms", "acute disseminated encephalomyelitis", "adem", "neuromyelitis optica", "nmo"
    ],
    "Epilepsy": [
        "epilepsy", "temporal lobe epilepsy", "mesial temporal sclerosis", "hippocampal sclerosis", "seizure focus"
    ],
    "Neurodegeneration": [
        "parkinson", "alzheimer", "frontotemporal dementia", "ftd", "progressive supranuclear palsy", "psp",
        "corticobasal degeneration", "cbd", "dlb", "lew?y body"
    ],
    "Infection / Inflammation (Neuro)": [
        "encephalitis", "meningitis", "abscess", "cerebritis", "tb meningitis", "pml"
    ],
    "Hydrocephalus": [
        "hydrocephalus", "normal pressure hydrocephalus", "nph", "evans index", "callosal angle"
    ],
    "Head & Neck": [
        "head and neck cancer", "oropharyngeal carcinoma", "thyroid nodule", "salivary gland tumor", "paraganglioma",
        "schwannoma", "perineural spread"
    ],

    # MSK — joints, tendons, sports, bone tumors
    "Rotator Cuff": [
        "rotator cuff", "supraspinatus tear", "infraspinatus tear", "subscapularis tear",
        "rotator cuff tendinopathy", "full-thickness tear", "partial-thickness tear"
    ],
    "Shoulder Instability / Labrum": [
        "bankart lesion", "hill-sachs", "alpsa", "slap tear", "glenoid bone loss", "capsulolabral"
    ],
    "ACL / Meniscus": [
        "acl tear", "anterior cruciate ligament", "meniscus tear", "bucket-handle tear", "ramp lesion",
        "radial meniscal tear", "root tear", "mcl", "pcl", "lcl", "lateral collateral ligament"
    ],
    "Cartilage / Osteochondral": [
        "chondral lesion", "osteochondral defect", "ocd", "osteochondritis dissecans", "chondromalacia"
    ],
    "Tendons & Entheses": [
        "tendinopathy", "tendon tear", "achilles tendinopathy", "tenosynovitis", "enthesitis",
        "gluteal tendinopathy", "hamstring origin tendinopathy"
    ],
    "Stress Fracture / Insufficiency": [
        "stress fracture", "insufficiency fracture", "marrow edema", "spondylolysis"
    ],
    "Bone Tumors": [
        "osteoid osteoma", "osteosarcoma", "ewing sarcoma", "chondrosarcoma",
        "enchondroma", "giant cell tumor", "chondroblastoma", "osteoblastoma"
    ],
    "Arthritis": [
        "osteoarthritis", "rheumatoid arthritis", "psoriatic arthritis", "gout", "calcium pyrophosphate deposition",
        "cppd", "septic arthritis", "infective arthritis"
    ],
    "Nerve Entrapment": [
        "carpal tunnel syndrome", "ulnar neuropathy", "tarsal tunnel", "peroneal neuropathy"
    ],
    "Spine Degeneration": [
        "disc herniation", "disc protrusion", "disc extrusion", "spinal stenosis", "foraminal stenosis",
        "facet arthropathy", "modic changes", "spondylolisthesis"
    ],
    "MSK Infection": [
        "osteomyelitis", "septic arthritis", "discitis", "pyomyositis", "abscess"
    ],

    # General radiology / reporting concepts that help retrieval
    "Radiomics / AI": [
        "radiomics", "deep learning", "machine learning", "cnn", "transformer model", "segmentation model",
        "radiogenomics"
    ],
    "Dose / Contrast": [
        "radiation dose", "dose reduction", "contrast-induced nephropathy", "iodinated contrast", "gadolinium deposition"
    ],
    "Reporting / Structured Reporting": [
        "structured report", "reporting system", "rsna", "radlex", "lies?on scoring", "bi-rads", "li-rads", "pi-rads", "ti-rads", "corads"
    ],
    "Complications": [
        "vasospasm", "dissection", "perforation", "device migration", "in-stent thrombosis",
        "hemorrhagic transformation", "hyperperfusion syndrome"
    ],
    "Outcome Scores": [
        "modified rankin scale", "mrs", "nih stroke scale", "nihss", "tici", "aspects"
    ],
}