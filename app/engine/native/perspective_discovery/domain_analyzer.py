"""Deterministic Domain Analyzer for AXIOM Native Perspective Discovery.

Provides deterministic keyword, phrase, and contextual domain classification, mapping research
topics to appropriate domains and associated research dimensions.

Supported Domains:
1. Healthcare and Medicine (ResearchDomain.HEALTHCARE_AND_MEDICINE / SCIENCE_AND_MEDICINE)
2. Finance and Economics (ResearchDomain.FINANCE_AND_ECONOMICS)
3. Education and Learning (ResearchDomain.EDUCATION_AND_LEARNING)
4. Technology and Software Engineering (ResearchDomain.TECHNOLOGY)
5. Science and Research (ResearchDomain.SCIENCE_AND_RESEARCH)
6. Business and Management (ResearchDomain.BUSINESS_AND_MANAGEMENT)
7. Law and Public Policy (ResearchDomain.POLICY_AND_GOVERNANCE)
8. Environment and Sustainability (ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY)
9. Society and Humanities (ResearchDomain.SOCIETY_AND_HUMANITIES)
10. General and Interdisciplinary (ResearchDomain.GENERAL_RESEARCH)

NOTE: This classification is purely heuristic and intended for context framing.
It is NOT equivalent to verified subject matter domain expertise.
"""

import re
from typing import Dict, List, Set, Tuple

from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    PerspectiveDiscoveryValidationError,
    ResearchDomain,
)


def _normalize_text_punctuation(text: str) -> str:
    """Normalize hyphens, dashes, slashes, and underscores to spaces for punctuation insensitivity."""
    return re.sub(r"[\-_/–—]+", " ", text)


def _get_morphological_variants(token: str) -> Set[str]:
    """Generate deterministic morphological variants (singular/base forms) for a token."""
    variants = {token}
    if token.endswith("ies") and len(token) > 4:
        variants.add(token[:-3] + "y")
    elif token.endswith("sses") and len(token) > 5:
        variants.add(token[:-2])
    elif token.endswith("s") and not token.endswith("ss") and len(token) > 3:
        variants.add(token[:-1])
    return variants


# Multi-word phrase mappings (weight: 2.5)
_DOMAIN_PHRASES: Dict[ResearchDomain, List[str]] = {
    ResearchDomain.HEALTHCARE_AND_MEDICINE: [
        "artificial intelligence in healthcare",
        "ai in healthcare",
        "ai-powered medical diagnosis",
        "clinical decision support",
        "medical diagnosis",
        "patient outcomes",
        "clinical applications",
        "clinical trial",
        "clinical trials",
        "drug discovery",
        "digital health",
        "healthcare delivery",
        "precision medicine",
        "medical ethics",
        "clinical safety",
        "diagnostic accuracy",
        "health economics",
        "medical records",
        "hospital administration",
        "patient care",
        "clinical validation",
        "medical device",
        "adverse reaction",
        "adverse events",
        "synthetic biology",
        "molecular biology",
        "gene editing",
        "immune response",
        "infectious disease",
        "cardiovascular disease",
        "cell biology",
        "neurodegenerative disease",
        "telemedicine",
        "genomic medicine",
        "electronic health record",
        "clinical efficacy",
        "treatment protocol",
        "oncology drug",
        "mrna vaccine",
        "public healthcare",
        "medical ai",
        "medical ai systems",
        "clinical ai",
        "medical devices",
        "clinical decision making",
        "medical decision making",
        "health data privacy",
        "patient privacy",
        "pharmacogenomics",
        "antimicrobial resistance",
        "epidemiological surveillance",
    ],
    ResearchDomain.FINANCE_AND_ECONOMICS: [
        "financial markets",
        "systemic risk",
        "monetary policy",
        "fiscal policy",
        "venture capital",
        "private equity",
        "capital market",
        "capital markets",
        "stock market",
        "inflation rate",
        "economic growth",
        "economic implications",
        "financial stability",
        "banking system",
        "asset allocation",
        "market liquidity",
        "balance sheet",
        "algorithmic trading",
        "fraud detection",
        "financial inclusion",
        "capital allocation",
        "credit risk",
        "market volatility",
        "macroeconomic trends",
        "portfolio management",
        "portfolio risk",
        "quantitative finance",
        "quantitative trading",
        "risk management",
        "financial trading",
        "interest rate",
        "central bank",
        "interest rate hikes",
        "bond yields",
        "debt contagion",
        "sovereign debt",
        "liquidity pools",
        "cross border payments",
        "macroprudential",
    ],
    ResearchDomain.EDUCATION_AND_LEARNING: [
        "personalized learning",
        "student assessment",
        "academic integrity",
        "teacher adoption",
        "educational accessibility",
        "learning outcomes",
        "higher education",
        "k-12 education",
        "online learning",
        "curriculum design",
        "pedagogical methods",
        "instructional design",
        "student engagement",
        "educational technology",
        "educational policy",
        "student protection",
        "secondary school",
        "elementary classroom",
        "digital pedagogy",
        "scholarly publishing",
        "inclusive classroom",
        "tenure policies",
        "gamified assessment",
    ],
    ResearchDomain.TECHNOLOGY: [
        "artificial intelligence",
        "machine learning",
        "deep learning",
        "neural network",
        "large language model",
        "cloud computing",
        "software engineering",
        "distributed system",
        "distributed systems",
        "operating system",
        "operating systems",
        "computer vision",
        "natural language processing",
        "data engineering",
        "quantum computing",
        "cyber security",
        "cybersecurity",
        "information security",
        "blockchain technology",
        "microservice architecture",
        "microservices architecture",
        "cloud infrastructure",
        "compiler design",
        "devops pipeline",
        "network drivers",
        "linux kernel",
        "buffer overflow",
        "automated fuzzing",
        "multithreaded worker",
        "event loop",
        "software supply chain",
        "supply chain security",
        "software supply chain security",
        "autonomous software agents",
        "autonomous agents",
        "cloud systems",
        "multi-tenant saas",
        "multi-tenant",
        "acid guarantees",
        "isolation level",
        "isolation levels",
        "concurrency control",
        "query performance",
        "access control",
        "tenant isolation",
        "storage engine",
        "storage engines",
        "relational database",
        "relational databases",
        "write-ahead log",
        "write-ahead logging",
    ],
    ResearchDomain.SCIENCE_AND_RESEARCH: [
        "scientific reproducibility",
        "experimental methodology",
        "peer review",
        "fundamental physics",
        "quantum mechanics",
        "astrophysics",
        "molecular chemistry",
        "laboratory experiments",
        "particle physics",
        "scientific discovery",
        "observational study",
        "falsifiability",
        "epistemic validity",
        "scientific research",
        "cryogenic electron",
        "macromolecular crystallography",
        "neutron star",
        "gravitational wave",
        "confirmation bias",
        "blind data analysis",
        "computational research",
        "experimental design",
        "scientific hypotheses",
    ],
    ResearchDomain.BUSINESS_AND_MANAGEMENT: [
        "business strategy",
        "corporate governance",
        "supply chain management",
        "supply chain",
        "organizational behavior",
        "change management",
        "human resources",
        "product management",
        "market entry",
        "competitive advantage",
        "business model",
        "operational efficiency",
        "unit economics",
        "organizational decision making",
        "decision making",
        "enterprise adoption",
        "supply chain resilience",
        "return on investment",
        "return on ai investment",
        "customer acquisition",
        "agile operating",
        "operating models",
        "cross border supply chain",
        "vendor insolvency",
        "workforce planning",
    ],
    ResearchDomain.POLICY_AND_GOVERNANCE: [
        "public policy",
        "regulatory compliance",
        "regulatory challenges",
        "statutory authority",
        "antitrust enforcement",
        "international law",
        "administrative law",
        "civil rights",
        "government agency",
        "foreign policy",
        "data privacy regulation",
        "constitutional law",
        "legal framework",
        "legal frameworks",
        "trade agreement",
        "public governance",
        "public administration",
        "public institutions",
        "public institution",
        "regulatory framework",
        "regulatory frameworks",
        "statutory immunity",
        "statutory requirements",
        "appellate court",
        "appellate courts",
        "judicial review",
        "legal liability",
        "legal accountability",
        "constitutional safeguards",
        "constitutional rights",
        "eminent domain",
        "binding arbitration",
        "privacy laws",
        "privacy law",
        "high impact ai",
        "automated decisions",
        "intellectual property",
        "intellectual property rights",
        "government oversight",
        "institutional accountability",
        "law enforcement",
    ],
    ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY: [
        "environmental sustainability",
        "climate change",
        "renewable energy",
        "carbon emissions",
        "biodiversity conservation",
        "circular economy",
        "ecological footprint",
        "green transition",
        "water resources",
        "clean technology",
        "clean energy",
        "environmental policy",
        "climate forecasting",
        "climate forecast",
        "climate modeling",
        "water resource",
        "water resource management",
        "resource management",
        "ocean acidification",
        "coral reef",
        "carbon sequestration",
        "arid regions",
        "topsoil erosion",
        "agroforestry",
        "battery storage",
        "lifecycle emissions",
        "environmental costs",
    ],
    ResearchDomain.SOCIETY_AND_HUMANITIES: [
        "social justice",
        "cultural heritage",
        "social inequality",
        "sociological study",
        "moral philosophy",
        "human rights",
        "demographic shift",
        "public opinion",
        "civic engagement",
        "community resilience",
        "media literacy",
        "historical analysis",
        "ethical concerns",
        "ethical implications",
        "human creativity",
        "human autonomy",
        "public trust",
        "social relationships",
        "cultural implications",
        "generative ai",
        "algorithmic discrimination",
        "technological progress",
        "social feeds",
        "ideological polarization",
        "archival preservation",
        "indigenous storytelling",
        "philosophical ethics",
    ],
    ResearchDomain.GENERAL_RESEARCH: [],
}

# Individual keyword mappings (weight: 1.0)
_DOMAIN_KEYWORDS: Dict[ResearchDomain, Set[str]] = {
    ResearchDomain.HEALTHCARE_AND_MEDICINE: {
        "healthcare",
        "health",
        "clinical",
        "patient",
        "patients",
        "hospital",
        "hospitals",
        "doctor",
        "doctors",
        "physician",
        "physicians",
        "nurse",
        "nurses",
        "medical",
        "medicine",
        "medicines",
        "disease",
        "diseases",
        "diagnosis",
        "diagnostic",
        "diagnostics",
        "diagnose",
        "diagnoses",
        "therapy",
        "therapies",
        "therapeutic",
        "therapeutics",
        "treatment",
        "treatments",
        "pharma",
        "pharmaceutical",
        "oncology",
        "cancer",
        "cardiology",
        "pathology",
        "radiology",
        "epidemiology",
        "biomedical",
        "surgery",
        "surgical",
        "surgeries",
        "triage",
        "dosage",
        "morbidity",
        "mortality",
        "vital",
        "care",
        "clinic",
        "clinics",
        "wellness",
        "genetics",
        "vaccine",
        "infection",
        "bacteria",
        "virus",
        "dna",
        "rna",
        "mutation",
        "neuroscience",
        "physiology",
        "bioethics",
        "outcomes",
        "outcome",
        "chemotherapy",
        "toxicity",
        "pathogen",
        "pathogens",
        "antimicrobial",
        "inpatient",
        "pharmacogenomics",
    },
    ResearchDomain.FINANCE_AND_ECONOMICS: {
        "finance",
        "financial",
        "banking",
        "bank",
        "banks",
        "economy",
        "economic",
        "economics",
        "market",
        "markets",
        "capital",
        "credit",
        "asset",
        "assets",
        "equity",
        "equities",
        "debt",
        "debts",
        "bond",
        "bonds",
        "stock",
        "stocks",
        "inflation",
        "liquidity",
        "investment",
        "investments",
        "investor",
        "investors",
        "invest",
        "investing",
        "trader",
        "traders",
        "trading",
        "portfolio",
        "portfolios",
        "monetary",
        "fiscal",
        "gdp",
        "fintech",
        "valuation",
        "yield",
        "yields",
        "derivative",
        "brokerage",
        "delinquency",
        "macroprudential",
        "sovereign",
        "contagion",
    },
    ResearchDomain.EDUCATION_AND_LEARNING: {
        "education",
        "educational",
        "educate",
        "learning",
        "learn",
        "learner",
        "learners",
        "student",
        "students",
        "teacher",
        "teachers",
        "school",
        "schools",
        "university",
        "universities",
        "classroom",
        "classrooms",
        "pedagogy",
        "pedagogical",
        "curriculum",
        "academic",
        "teaching",
        "tuition",
        "literacy",
        "assessment",
        "grading",
        "instruction",
        "instructional",
        "pupil",
        "pupils",
        "neurodivergent",
        "tenure",
    },
    ResearchDomain.TECHNOLOGY: {
        "algorithm",
        "algorithms",
        "api",
        "apis",
        "architecture",
        "architectures",
        "backend",
        "cloud",
        "code",
        "coding",
        "compiler",
        "compilers",
        "compute",
        "computing",
        "cpu",
        "gpu",
        "cybersecurity",
        "database",
        "databases",
        "devops",
        "docker",
        "encryption",
        "frontend",
        "git",
        "hardware",
        "kubernetes",
        "latency",
        "linux",
        "microservices",
        "microservice",
        "network",
        "networks",
        "networking",
        "protocol",
        "protocols",
        "python",
        "robotics",
        "scalability",
        "server",
        "servers",
        "software",
        "throughput",
        "toolchain",
        "driver",
        "drivers",
        "fuzzing",
        "firmware",
        "kernel",
        "multithreaded",
        "asynchronous",
        "security",
        "postgresql",
        "postgres",
        "mysql",
        "sql",
        "acid",
        "mvcc",
        "innodb",
        "locking",
        "deadlock",
        "deadlocks",
        "indexing",
        "index",
        "indexes",
        "transactions",
        "transaction",
        "isolation",
        "concurrency",
        "replication",
        "tenant",
        "saas",
        "maintainability",
        "query",
    },
    ResearchDomain.SCIENCE_AND_RESEARCH: {
        "science",
        "scientific",
        "scientist",
        "scientists",
        "physics",
        "chemistry",
        "experiment",
        "experiments",
        "experimental",
        "laboratory",
        "laboratories",
        "hypothesis",
        "hypotheses",
        "reproducibility",
        "reproducible",
        "quantum",
        "astronomy",
        "cosmology",
        "spectroscopy",
        "particle",
        "collider",
        "falsification",
        "falsifiability",
        "methodology",
        "crystallography",
        "astrophysical",
        "astrophysics",
        "microscope",
        "gravitational",
    },
    ResearchDomain.BUSINESS_AND_MANAGEMENT: {
        "business",
        "businesses",
        "management",
        "manager",
        "managers",
        "corporate",
        "enterprise",
        "enterprises",
        "executive",
        "leadership",
        "strategy",
        "strategies",
        "strategic",
        "merger",
        "mergers",
        "acquisition",
        "acquisitions",
        "workforce",
        "stakeholder",
        "stakeholders",
        "logistics",
        "procurement",
        "organization",
        "organizations",
        "organizational",
        "operations",
        "operational",
        "productivity",
        "roi",
        "commercial",
        "resilience",
        "conglomerate",
        "conglomerates",
        "insolvency",
        "vendor",
        "vendors",
    },
    ResearchDomain.POLICY_AND_GOVERNANCE: {
        "law",
        "laws",
        "legal",
        "policy",
        "policies",
        "regulatory",
        "regulation",
        "regulations",
        "regulate",
        "regulates",
        "regulating",
        "regulated",
        "statute",
        "statutes",
        "statutory",
        "court",
        "courts",
        "litigation",
        "compliance",
        "jurisdiction",
        "treaty",
        "treaties",
        "enforcement",
        "enforce",
        "government",
        "governments",
        "governmental",
        "govern",
        "governs",
        "governing",
        "governed",
        "governance",
        "legislative",
        "legislation",
        "legislature",
        "antitrust",
        "sanctions",
        "surveillance",
        "accountability",
        "institution",
        "institutions",
        "rights",
        "liability",
        "liabilities",
        "oversight",
        "judiciary",
        "judicial",
        "jurisprudence",
        "arbitration",
        "immunity",
        "zoning",
        "constitutional",
    },
    ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY: {
        "environment",
        "environmental",
        "sustainability",
        "sustainable",
        "climate",
        "carbon",
        "ecology",
        "ecological",
        "biodiversity",
        "conservation",
        "conserve",
        "pollution",
        "emissions",
        "emission",
        "renewable",
        "renewables",
        "solar",
        "wind",
        "deforestation",
        "water",
        "resource",
        "resources",
        "forestry",
        "wildlife",
        "ocean",
        "oceans",
        "marine",
        "ecosystem",
        "ecosystems",
        "acidification",
        "erosion",
        "sequestration",
        "agroforestry",
        "topsoil",
        "trophic",
        "calcification",
    },
    ResearchDomain.SOCIETY_AND_HUMANITIES: {
        "culture",
        "cultural",
        "cultures",
        "society",
        "societies",
        "societal",
        "social",
        "sociology",
        "philosophy",
        "philosophical",
        "ethics",
        "ethical",
        "morality",
        "moral",
        "anthropology",
        "humanities",
        "human",
        "humans",
        "humanity",
        "creativity",
        "creative",
        "autonomy",
        "community",
        "communities",
        "history",
        "historical",
        "literature",
        "demographic",
        "demographics",
        "discrimination",
        "inequality",
        "trust",
        "polarization",
        "disintermediation",
        "storytelling",
        "archival",
        "indigenous",
    },
    ResearchDomain.GENERAL_RESEARCH: set(),
}

# Horizontal technological enablers that should NOT override a substantive vertical domain
_HORIZONTAL_ENABLERS = {
    "artificial intelligence",
    "machine learning",
    "deep learning",
    "neural network",
    "neural networks",
    "large language model",
    "large language models",
    "algorithm",
    "algorithms",
    "software",
    "automation",
    "data",
    "computing",
    "ai",
}

# Explicit topic dimension patterns detectable in query prompts
_EXPLICIT_DIMENSIONS = [
    ("clinical applications", "Clinical Applications & Diagnostic Feasibility"),
    ("patient outcomes", "Patient Outcomes, Clinical Safety & Efficacy"),
    ("economic implications", "Economic Implications, Cost-Effectiveness & Resource Allocation"),
    ("regulatory challenges", "Regulatory Challenges, Policy Compliance & Governance"),
    ("ethical concerns", "Ethical Concerns, Algorithmic Bias & Equity Safeguards"),
    ("acid", "Transactions, ACID Guarantees & Isolation Levels"),
    ("transactions", "Transactions, ACID Guarantees & Isolation Levels"),
    ("concurrency", "Concurrency Control, Locking & Deadlocks"),
    ("deadlocks", "Concurrency Control, Locking & Deadlocks"),
    ("locking", "Concurrency Control, Locking & Deadlocks"),
    ("indexing", "Indexing Strategies & Query Performance"),
    ("query performance", "Indexing Strategies & Query Performance"),
    ("tenant isolation", "Security, Access Control & Tenant Isolation"),
    ("access control", "Security, Access Control & Tenant Isolation"),
    ("maintainability", "Scalability, Operations & Maintainability"),
    ("risks", "Failure Modes, Vulnerability Vectors & Critical Risk Assessment"),
    ("security", "Security Architecture, Privacy & Attack Surfaces"),
    ("scalability", "Scalability, Latency & Performance Benchmarks"),
    ("architecture", "Technical Architecture & System Mechanics"),
    ("accessibility", "Accessibility, Equity & Distributional Reach"),
    ("workforce", "Workforce Impact, Clinician Workflow & Adoption"),
]

# Rich, domain-specific investigative dimensions
_DOMAIN_DIMENSIONS: Dict[ResearchDomain, List[str]] = {
    ResearchDomain.HEALTHCARE_AND_MEDICINE: [
        "Clinical Applications, Diagnostic Accuracy & Treatment Planning",
        "Patient Outcomes, Clinical Safety & Adverse Event Mitigation",
        "Healthcare Economics, Cost-Effectiveness & Resource Allocation",
        "Medical Ethics, Algorithmic Bias & Patient Privacy Safeguards",
        "Regulatory Compliance, FDA/MDR Validation & Clinical Governance",
        "Clinical Efficacy, Safety Profile & Adverse Reactions",
    ],
    ResearchDomain.FINANCE_AND_ECONOMICS: [
        "Macroeconomic Trends, Monetary Policy & Market Cycles",
        "Financial Stability, Systemic Risk & Market Contagion",
        "Capital Allocation, Unit Economics & ROI Horizons",
        "Market Microstructure, Liquidity & Algorithmic Execution",
        "Regulatory Oversight, Compliance & Financial Governance",
    ],
    ResearchDomain.EDUCATION_AND_LEARNING: [
        "Learning Outcomes, Cognitive Development & Mastery Measurement",
        "Student Equity, Universal Accessibility & Digital Inclusion",
        "Teacher Workflow, Instructional Agency & Institutional Adoption",
        "Assessment Integrity, Anti-Cheating & Diagnostic Evaluation",
        "Educational Economics, School Financing & Policy Governance",
    ],
    ResearchDomain.TECHNOLOGY: [
        "Technical Architecture & System Mechanics",
        "Scalability, Latency & Performance Benchmarks",
        "Security Architecture, Privacy & Attack Surfaces",
        "Engineering Implementation Feasibility & Toolchain",
        "Interoperability, Standards & Ecosystem Integration",
    ],
    ResearchDomain.SCIENCE_AND_RESEARCH: [
        "Methodological Rigor, Statistical Power & Experimental Design",
        "Empirical Reproducibility, Open Data & Verification Protocols",
        "Theoretical Models, Falsifiability & Conceptual Frameworks",
        "Instrumentation, Measurement Error & Observational Limits",
        "Scientific Ethics, Collaborative Governance & Research Impact",
    ],
    ResearchDomain.BUSINESS_AND_MANAGEMENT: [
        "Corporate Strategy, Competitive Moats & Market Positioning",
        "Operational Efficiency, Process Re-engineering & Scalability",
        "Organizational Culture, Change Management & Talent Retention",
        "Supply Chain Resilience, Vendor Risk & Logistics Optimization",
        "Value Creation, Revenue Models & Long-Term Sustainability",
    ],
    ResearchDomain.POLICY_AND_GOVERNANCE: [
        "Statutory Authority, Legislative Frameworks & Jurisdictional Scope",
        "Institutional Oversight, Enforcement Capacity & Compliance Costs",
        "Constitutional Principles, Civil Liberties & Administrative Law",
        "Stakeholder Coalitions, Public Accountability & Transparency",
        "Geopolitical Alignment, International Treaties & Cross-Border Precedents",
    ],
    ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY: [
        "Ecological Systems, Biodiversity & Habitat Preservation",
        "Carbon Accounting, Emission Offsets & Climate Mitigation",
        "Resource Circularity, Waste Reduction & Lifecycle Analysis",
        "Renewable Energy Transition, Grid Integration & Storage",
        "Environmental Regulation, ESG Compliance & Climate Policy",
    ],
    ResearchDomain.SOCIETY_AND_HUMANITIES: [
        "Cultural Dynamics, Historical Precedents & Societal Evolution",
        "Equity, Distributional Impact & Demographic Vulnerabilities",
        "Ethical Implications, Moral Philosophy & Normative Frameworks",
        "Community Agency, Public Discourse & Collective Well-being",
        "Human Flourishing, Educational Impact & Identity Dynamics",
    ],
    ResearchDomain.GENERAL_RESEARCH: [
        "Foundational Principles, Core Definitions & Historical Evolution",
        "Empirical Literature Consensus, Conflicting Evidence & Methodologies",
        "Practical Implementation, Feasibility & Operational Realities",
        "Critical Failure Modes, Unintended Consequences & Risk Factors",
        "Future Trajectories, Open Theoretical Questions & Next Frontiers",
    ],
}

# Deterministic domain priority for tie-breaking: substantive vertical domains precede general tech
_TIE_BREAKER_PRIORITY: List[ResearchDomain] = [
    ResearchDomain.HEALTHCARE_AND_MEDICINE,
    ResearchDomain.FINANCE_AND_ECONOMICS,
    ResearchDomain.EDUCATION_AND_LEARNING,
    ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY,
    ResearchDomain.POLICY_AND_GOVERNANCE,
    ResearchDomain.BUSINESS_AND_MANAGEMENT,
    ResearchDomain.SCIENCE_AND_RESEARCH,
    ResearchDomain.SOCIETY_AND_HUMANITIES,
    ResearchDomain.TECHNOLOGY,
    ResearchDomain.GENERAL_RESEARCH,
]


class DomainAnalyzer:
    """Deterministic, heuristic domain analyzer with contextual topic intelligence."""

    def __init__(self) -> None:
        pass

    def extract_topic_dimensions(self, topic: str) -> List[str]:
        """Extract explicit domain and research inquiry dimensions from the topic text."""
        clean = topic.lower()
        punct_clean = _normalize_text_punctuation(clean)
        dimensions: List[str] = []
        for phrase, label in _EXPLICIT_DIMENSIONS:
            p_clean = _normalize_text_punctuation(phrase)
            if (phrase in clean or p_clean in punct_clean) and label not in dimensions:
                dimensions.append(label)
        return dimensions

    def analyze(self, topic: str) -> DomainProfile:
        """Classify topic into a ResearchDomain and return its DomainProfile.

        Args:
            topic: Topic string to classify.

        Returns:
            DomainProfile with classified domain, heuristic confidence, detected keywords,
            domain-specific research dimensions, and detected topic dimensions.

        Raises:
            PerspectiveDiscoveryValidationError: If topic is empty or whitespace only.
        """
        if not topic or not isinstance(topic, str) or not topic.strip():
            raise PerspectiveDiscoveryValidationError(
                "Topic cannot be empty or whitespace only for domain analysis."
            )

        clean_topic = topic.strip().lower()
        punct_clean = _normalize_text_punctuation(clean_topic)
        raw_tokens = set(re.findall(r"\b[a-z0-9]+\b", punct_clean))

        domain_scores: Dict[ResearchDomain, float] = {d: 0.0 for d in _TIE_BREAKER_PRIORITY}
        detected_keywords_by_domain: Dict[ResearchDomain, List[str]] = {
            d: [] for d in _TIE_BREAKER_PRIORITY
        }

        # 1. Multi-word phrase matching (weight 2.5)
        for domain, phrases in _DOMAIN_PHRASES.items():
            for phrase in phrases:
                p_clean = _normalize_text_punctuation(phrase.lower())
                if phrase in clean_topic or p_clean in punct_clean:
                    domain_scores[domain] += 2.5
                    if phrase not in detected_keywords_by_domain[domain]:
                        detected_keywords_by_domain[domain].append(phrase)

        # 2. Individual keyword matching (weight 1.0)
        # Each raw token in the topic can match at most once per domain
        for domain, keywords in _DOMAIN_KEYWORDS.items():
            for token in raw_tokens:
                variants = _get_morphological_variants(token)
                matched_variants = variants.intersection(keywords)
                if matched_variants:
                    domain_scores[domain] += 1.0
                    kw_to_record = sorted(matched_variants)[0]
                    if kw_to_record not in detected_keywords_by_domain[domain]:
                        detected_keywords_by_domain[domain].append(kw_to_record)

        # 3. Contextual Horizontal Enabler Modulation:
        # If a substantive application domain (e.g. Healthcare, Finance, Education, Policy, Environment)
        # has substantial signals, horizontal technology enablers should not override the application domain.
        has_horizontal_enabler = any(
            enabler in clean_topic or enabler in punct_clean for enabler in _HORIZONTAL_ENABLERS
        )

        vertical_domains = [
            ResearchDomain.HEALTHCARE_AND_MEDICINE,
            ResearchDomain.FINANCE_AND_ECONOMICS,
            ResearchDomain.EDUCATION_AND_LEARNING,
            ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY,
            ResearchDomain.POLICY_AND_GOVERNANCE,
            ResearchDomain.BUSINESS_AND_MANAGEMENT,
            ResearchDomain.SCIENCE_AND_RESEARCH,
            ResearchDomain.SOCIETY_AND_HUMANITIES,
        ]

        # Pure infrastructure technology keywords that preserve technology domain classification
        pure_tech_keywords = {
            "kubernetes",
            "microservices",
            "compiler",
            "kernel",
            "operating",
            "server",
            "devops",
            "docker",
            "cpu",
            "gpu",
            "protocol",
            "fuzzing",
            "multithreaded",
            "driver",
            "firmware",
            "security",
            "cybersecurity",
            "postgresql",
            "postgres",
            "mysql",
            "database",
            "databases",
            "sql",
            "acid",
            "mvcc",
            "innodb",
            "concurrency",
            "indexing",
            "deadlock",
            "deadlocks",
            "replication",
            "tenant",
        }
        has_pure_tech = bool(raw_tokens.intersection(pure_tech_keywords))

        if has_horizontal_enabler and not has_pure_tech:
            active_verticals = [v for v in vertical_domains if domain_scores[v] >= 1.0]
            if active_verticals:
                domain_scores[ResearchDomain.TECHNOLOGY] *= 0.5
                for v_domain in active_verticals:
                    # Boost the application domain when AI/software is applied to it
                    domain_scores[v_domain] *= 1.5

        # Extract explicit topic dimensions
        detected_dims = self.extract_topic_dimensions(topic)

        # Compute total matched score
        total_score = sum(domain_scores.values())

        if total_score <= 0.0:
            return DomainProfile(
                domain=ResearchDomain.GENERAL_RESEARCH,
                confidence=0.50,
                detected_keywords=[],
                detected_dimensions=detected_dims,
                research_dimensions=_DOMAIN_DIMENSIONS[ResearchDomain.GENERAL_RESEARCH],
                classification_method="deterministic_keyword_heuristic",
                heuristic_notes=(
                    "Heuristic classification: No specialized domain keywords matched. "
                    "Defaulted to General Research. Not equivalent to verified domain expertise."
                ),
            )

        # Determine winner using deterministic tie-breaking
        best_domain = max(
            _TIE_BREAKER_PRIORITY,
            key=lambda d: (domain_scores[d], -_TIE_BREAKER_PRIORITY.index(d)),
        )
        best_score = domain_scores[best_domain]

        # Identify secondary competing domain if present for diagnostic transparency
        competing = [
            d for d in _TIE_BREAKER_PRIORITY
            if d != best_domain and domain_scores[d] >= 2.0
        ]
        secondary_domain = (
            max(competing, key=lambda d: (domain_scores[d], -_TIE_BREAKER_PRIORITY.index(d)))
            if competing else None
        )
        secondary_score = domain_scores[secondary_domain] if secondary_domain else 0.0

        if best_score < 1.0:
            return DomainProfile(
                domain=ResearchDomain.GENERAL_RESEARCH,
                confidence=0.50,
                detected_keywords=[],
                detected_dimensions=detected_dims,
                research_dimensions=_DOMAIN_DIMENSIONS[ResearchDomain.GENERAL_RESEARCH],
                classification_method="deterministic_keyword_heuristic",
                heuristic_notes=(
                    "Heuristic classification: Insufficient keyword confidence. "
                    "Defaulted to General Research. Not equivalent to verified domain expertise."
                ),
            )

        # Calculate normalized confidence [0.55, 0.95]
        score_ratio = best_score / (total_score + 0.1)
        confidence = round(min(0.95, max(0.55, 0.50 + score_ratio * 0.45)), 2)

        secondary_note = (
            f" Secondary domain signal: '{secondary_domain.value}' (score: {secondary_score:.1f})."
            if secondary_domain else ""
        )

        return DomainProfile(
            domain=best_domain,
            confidence=confidence,
            detected_keywords=sorted(detected_keywords_by_domain[best_domain]),
            detected_dimensions=detected_dims,
            research_dimensions=_DOMAIN_DIMENSIONS[best_domain],
            classification_method="deterministic_keyword_heuristic",
            heuristic_notes=(
                f"Heuristic classification matched domain '{best_domain.value}' (score: {best_score:.1f})."
                f"{secondary_note} Deterministic keyword/phrase heuristic; not equivalent to verified domain expertise."
            ),
        )
