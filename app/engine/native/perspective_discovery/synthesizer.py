"""Perspective Synthesizer for AXIOM Native Perspective Discovery.

Generates structured candidate perspectives encompassing analytical, skeptical, strategic,
practitioner, empirical, and theoretical investigative stances. Combines upstream LLM
generation via PerspectiveProviderAdapter with deterministic domain-heuristic fallbacks.

CRITICAL: Deterministic fallbacks explicitly record is_synthetic=True and
evidence_type=SYNTHETIC_FALLBACK in their provenance. Synthetic fallbacks are never
silently claimed as LLM-generated.
"""

import logging
from typing import Dict, List, Optional, Tuple

from app.engine.native.orchestrator.exceptions import (
    OrchestratorCancellationError,
    OrchestratorTimeoutError,
)
from app.engine.native.perspective_discovery.adapter import PerspectiveProviderAdapter
from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    EvidenceType,
    PerspectiveDiscoveryError,
    PerspectiveItem,
    PerspectiveProvenanceItem,
    ResearchDomain,
)
from app.engine.native.topic_utils import summarize_topic_label

logger = logging.getLogger("axiom.engine.perspective_discovery.synthesizer")

_DOMAIN_TITLES: Dict[ResearchDomain, str] = {
    ResearchDomain.HEALTHCARE_AND_MEDICINE: "Healthcare & Clinical Systems",
    ResearchDomain.FINANCE_AND_ECONOMICS: "Macroeconomic & Capital Markets",
    ResearchDomain.EDUCATION_AND_LEARNING: "Education & Learning Systems",
    ResearchDomain.TECHNOLOGY: "Technology & Software Systems",
    ResearchDomain.SCIENCE_AND_RESEARCH: "Scientific Research & Methodology",
    ResearchDomain.BUSINESS_AND_MANAGEMENT: "Business & Organizational Strategy",
    ResearchDomain.POLICY_AND_GOVERNANCE: "Policy, Law & Governance",
    ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY: "Environment & Ecological Systems",
    ResearchDomain.SOCIETY_AND_HUMANITIES: "Societal & Humanities Studies",
    ResearchDomain.GENERAL_RESEARCH: "Interdisciplinary Research",
}


def _build_domain_specs(
    domain: ResearchDomain,
    topic: str,
    domain_profile: DomainProfile,
) -> List[Tuple[str, str, EpistemicStance, List[str], List[str], float]]:
    """Build domain-specific raw perspective candidate specifications.

    Guarantees rich domain grounding across all six epistemic stances:
    Analytical, Skeptical, Strategic, Practitioner, Empirical, and Theoretical.
    Directly incorporates detected topic dimensions when present.
    """
    topic = summarize_topic_label(topic)
    detected = domain_profile.detected_dimensions or []
    detected_str = f" Key focus areas include: {', '.join(detected)}." if detected else ""

    # =========================================================================
    # 1. HEALTHCARE AND MEDICINE
    # =========================================================================
    if domain in (ResearchDomain.HEALTHCARE_AND_MEDICINE, ResearchDomain.SCIENCE_AND_MEDICINE):
        has_clin_app = any("clinical application" in d for d in detected)
        has_outcomes = any("patient outcome" in d or "outcome" in d for d in detected)
        has_econ = any("economic" in d for d in detected)
        has_reg = any("regulat" in d for d in detected)
        has_ethics = any("ethic" in d or "risk" in d for d in detected)

        return [
            (
                "Clinical Workflow & Bedside Practice Lead",
                (
                    f"Assesses hands-on clinical utility, point-of-care feasibility, EHR/EMR integration, "
                    f"clinician workflow disruption, and bedside diagnostic adoption for {topic}."
                    f"{' Focuses explicitly on clinical applications.' if has_clin_app else detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What are the primary clinical applications, bedside integration hurdles, and operational workflows for {topic}?",
                    f"How do frontline physicians, nurses, and allied clinicians interact with {topic} during time-critical patient care?",
                    f"What clinical training protocols and emergency fallback procedures are needed when system errors occur?",
                ],
                [
                    f"{topic} clinical applications",
                    f"{topic} bedside workflow",
                    "clinician adoption EHR",
                    "point-of-care implementation",
                ],
                0.86,
            ),
            (
                "Medical Ethics & Patient Safety Risk Analyst",
                (
                    f"Applies adversarial clinical risk scrutiny, bioethics evaluation, and patient safety oversight to {topic}. "
                    f"Investigates diagnostic error rates, algorithmic bias across patient demographics, and liability."
                    f"{' Examines ethical concerns, risks, and contraindications.' if has_ethics else detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What are the most critical patient safety risks, diagnostic failure modes, and adverse clinical events in {topic}?",
                    f"What ethical concerns, algorithmic bias vectors, and demographic disparities exist in clinical recommendations?",
                    f"How are medical malpractice, clinician over-reliance, and patient autonomy governed when failures occur?",
                ],
                [
                    f"{topic} patient safety risks",
                    f"{topic} ethical concerns",
                    "diagnostic failure modes",
                    "algorithmic bias healthcare",
                ],
                0.88,
            ),
            (
                "Health Economics & Healthcare Systems Strategist",
                (
                    f"Evaluates {topic} from an institutional health economics perspective, analyzing economic implications, "
                    f"cost-effectiveness, hospital capital expenditure, and payer reimbursement models (CMS/private payers)."
                    f"{' Focuses explicitly on economic implications.' if has_econ else detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"What are the macroeconomic implications, cost-effectiveness ratios, and reimbursement pathways for {topic}?",
                    f"How will hospital systems, private insurers, and public healthcare programs allocate resources for {topic}?",
                    f"What systemic second-order effects will {topic} have on healthcare workforce distribution and health equity?",
                ],
                [
                    f"{topic} economic implications",
                    f"{topic} health economics",
                    "payer reimbursement models",
                    "hospital capital allocation",
                ],
                0.85,
            ),
            (
                "Clinical Diagnostics & Medical Systems Analyst",
                (
                    f"Deconstructs diagnostic sensitivity and specificity, clinical benchmark metrics, quantitative patient data, "
                    f"and medical telemetry architectures governing {topic}."
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What are the precise clinical mechanisms, diagnostic sensitivity/specificity metrics, and quantitative benchmarks for {topic}?",
                    f"How do diagnostic accuracy and clinical outcomes quantitatively compare against existing gold-standard care?",
                    f"What data standards (FHIR, HL7) and physiological data integration structures best capture clinical dynamics in {topic}?",
                ],
                [
                    f"{topic} diagnostic sensitivity",
                    f"{topic} clinical metrics",
                    "medical decision support",
                    "clinical validation benchmarks",
                ],
                0.87,
            ),
            (
                "Clinical Evidence & Patient Outcomes Specialist",
                (
                    f"Investigates empirical validation datasets, randomized controlled trials (RCTs), prospective observational studies, "
                    f"and statistically verified patient outcomes for {topic}."
                    f"{' Directly targets verified patient outcomes.' if has_outcomes else detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What randomized clinical trials and prospective empirical studies substantiate claims made about {topic}?",
                    f"Are observed improvements in patient outcomes, morbidity, and mortality statistically significant and reproducible?",
                    f"What observational gaps and clinical trial limitations remain unaddressed in the peer-reviewed medical literature?",
                ],
                [
                    f"{topic} patient outcomes",
                    f"{topic} randomized clinical trials",
                    "empirical medical evidence",
                    "statistical clinical efficacy",
                ],
                0.84,
            ),
            (
                "Translational Medicine & Bio-Computational Foundations Scholar",
                (
                    f"Examines {topic} through foundational biomedical informatics principles, causal disease modeling, "
                    f"pathophysiological frameworks, and computational biology paradigms."
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What foundational biomedical principles, causal disease models, and pathophysiological frameworks underpin {topic}?",
                    f"How do competing biomedical paradigms explain mechanisms of action and therapeutic response in {topic}?",
                    f"What are the theoretical limits of automated clinical inference, biological prediction, and causal reasoning in medicine?",
                ],
                [
                    f"{topic} translational medicine",
                    f"{topic} biomedical informatics",
                    "pathophysiological theory",
                    "computational biology models",
                ],
                0.80,
            ),
            (
                "Healthcare Regulatory Compliance & Clinical Governance Officer",
                (
                    f"Examines statutory medical device regulation (SaMD), FDA clearance pathways (510(k), PMA, De Novo), "
                    f"clinical trial oversight, and patient privacy (HIPAA) compliance for {topic}."
                    f"{' Addresses critical regulatory challenges.' if has_reg else detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What regulatory challenges, FDA clearance pathways, and CE-mark standards govern deployment of {topic}?",
                    f"How are patient privacy, HIPAA protections, and sensitive protected health information (PHI) governed in {topic}?",
                    f"What post-market surveillance regimes and adverse event reporting systems are legally mandated for {topic}?",
                ],
                [
                    f"{topic} regulatory challenges",
                    f"{topic} FDA clearance SaMD",
                    "HIPAA patient privacy",
                    "clinical governance regulation",
                ],
                0.83,
            ),
            (
                "Global Health Systems & Resource Allocation Strategist",
                (
                    f"Evaluates global healthcare access equity, health technology transfer, infrastructure readiness, "
                    f"and public health impact for {topic}."
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How does {topic} affect healthcare delivery costs, global access equity, and underserved population outcomes?",
                    f"What public health infrastructure and human capital investments are required across diverse health systems for {topic}?",
                    f"How do public health agencies and international bodies monitor population-level health impacts of {topic}?",
                ],
                [
                    f"{topic} global health access",
                    f"{topic} health equity",
                    "public health infrastructure",
                    "healthcare resource allocation",
                ],
                0.81,
            ),
        ]

    # =========================================================================
    # 2. FINANCE AND ECONOMICS
    # =========================================================================
    if domain == ResearchDomain.FINANCE_AND_ECONOMICS:
        return [
            (
                "Quantitative Financial & Econometric Systems Analyst",
                (
                    f"Deconstructs pricing models, market microstructure, portfolio risk metrics, "
                    f"and econometric dynamics governing {topic}.{detected_str}"
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What are the precise quantitative risk models, pricing dynamics, and market mechanics governing {topic}?",
                    f"How do benchmark yields, volatility surfaces, and liquidity metrics behave under normal versus stressed conditions?",
                    f"What econometric equations best capture systemic transmission channels in {topic}?",
                ],
                [
                    f"{topic} econometric models",
                    f"{topic} quantitative risk",
                    "market microstructure",
                    "liquidity metrics",
                ],
                0.86,
            ),
            (
                "Systemic Financial Risk & Capital Volatility Skeptic",
                (
                    f"Examines vulnerability vectors, systemic contagion, counterparty risk, asset bubbles, "
                    f"and tail-risk scenarios associated with {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What are the primary systemic risk vectors, insolvency risks, and contagion channels created by {topic}?",
                    f"What negative market indicators or counter-evidence contradict prevailing economic assumptions?",
                    f"Where do liquidity guarantees and capital adequacy models fail during severe market stress?",
                ],
                [
                    f"{topic} systemic risk",
                    f"{topic} financial contagion",
                    "tail risk analysis",
                    "market crash vulnerability",
                ],
                0.88,
            ),
            (
                "Macroeconomic Strategy & Capital Allocation Architect",
                (
                    f"Evaluates {topic} from an institutional macroeconomic perspective, analyzing central bank policy, "
                    f"capital allocation shifts, regulatory frameworks (Basel III/SEC), and long-term economic growth.{detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How does {topic} reshape monetary policy transmission, sovereign debt dynamics, and capital markets?",
                    f"What regulatory oversight standards and macroprudential constraints govern long-term viability?",
                    f"What are the major capital reallocation trends and competitive disruptions driven by {topic}?",
                ],
                [
                    f"{topic} macroeconomic strategy",
                    f"{topic} monetary policy",
                    "capital allocation trends",
                    "macroprudential regulation",
                ],
                0.84,
            ),
            (
                "Institutional Trading & Financial Operations Lead",
                (
                    f"Assesses trading execution workflows, settlement infrastructure, compliance monitoring, "
                    f"and operational resilience for {topic}.{detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What practical operational and compliance bottlenecks arise during institutional execution of {topic}?",
                    f"What clearing, custody, and settlement systems are required to maintain transactional integrity?",
                    f"How do treasury and trading desks handle operational disruptions and trade reconciliation errors?",
                ],
                [
                    f"{topic} trading operations",
                    f"{topic} clearing settlement",
                    "institutional execution",
                    "operational compliance",
                ],
                0.85,
            ),
            (
                "Empirical Econometrics & Market Data Specialist",
                (
                    f"Investigates historical price series, econometric regressions, backtested strategies, "
                    f"and empirical statistical distributions for {topic}.{detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What empirical datasets, backtests, and regression analyses support performance claims regarding {topic}?",
                    f"Are observed abnormal returns or economic efficiencies statistically robust after transaction costs?",
                    f"What observational sample biases distort historical performance records in this market segment?",
                ],
                [
                    f"{topic} empirical backtesting",
                    f"{topic} econometric regression",
                    "historical price data",
                    "statistical arbitrage data",
                ],
                0.83,
            ),
            (
                "Monetary Theory & Financial Economics Scholar",
                (
                    f"Examines {topic} from first-principles monetary theory, general equilibrium models, "
                    f"and foundational financial economics paradigms.{detected_str}"
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What monetary axioms, utility theories, and equilibrium frameworks explain {topic}?",
                    f"How do competing economic schools (Keynesian, Austrian, Monetarist) interpret the phenomena of {topic}?",
                    f"What theoretical bounds limit asset price rationality and information efficiency in this domain?",
                ],
                [
                    f"{topic} monetary theory",
                    f"{topic} general equilibrium",
                    "efficient market hypothesis",
                    "theoretical financial economics",
                ],
                0.80,
            ),
            (
                "Financial Regulatory Compliance & SEC Governance Officer",
                (
                    f"Examines statutory securities regulations, anti-money laundering (AML/KYC), fiduciary duties, "
                    f"and consumer protection compliance for {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What statutory securities frameworks, SEC/CFTC mandates, and disclosure standards govern {topic}?",
                    f"How are market manipulation, insider dealing, and consumer protection risks mitigated in {topic}?",
                    f"What cross-border regulatory arbitrage and jurisdictional frictions impact enforcement?",
                ],
                [
                    f"{topic} SEC regulatory compliance",
                    f"{topic} securities law",
                    "anti money laundering AML",
                    "fiduciary duty oversight",
                ],
                0.82,
            ),
        ]

    # =========================================================================
    # 3. EDUCATION AND LEARNING
    # =========================================================================
    if domain == ResearchDomain.EDUCATION_AND_LEARNING:
        return [
            (
                "Pedagogical Analytics & Curriculum Systems Analyst",
                (
                    f"Deconstructs instructional models, learning progression benchmarks, curricular alignment, "
                    f"and pedagogical feedback systems for {topic}.{detected_str}"
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What instructional design frameworks, cognitive scaffolding models, and curricular standards govern {topic}?",
                    f"How do formative and summative learning metrics quantitatively shift following the introduction of {topic}?",
                    f"What data structures best capture individualized student progress and skill mastery?",
                ],
                [
                    f"{topic} pedagogical design",
                    f"{topic} curriculum analytics",
                    "learning progression metrics",
                    "instructional scaffolding",
                ],
                0.85,
            ),
            (
                "Academic Integrity & Educational Equity Skeptic",
                (
                    f"Applies critical scrutiny to digital divide disparities, academic integrity risks, student data privacy, "
                    f"and cognitive over-reliance associated with {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What academic integrity risks, plagiarism vulnerabilities, and assessment breakdowns are triggered by {topic}?",
                    f"How does {topic} exacerbate socio-economic inequalities, digital divide gaps, and student access disparities?",
                    f"What are the negative cognitive impacts of automated educational reliance on critical thinking skills?",
                ],
                [
                    f"{topic} academic integrity",
                    f"{topic} educational equity",
                    "digital divide students",
                    "student data privacy",
                ],
                0.88,
            ),
            (
                "Institutional Education Strategy & Policy Architect",
                (
                    f"Evaluates {topic} from an institutional leadership and policy perspective, analyzing school board adoption, "
                    f"accreditation standards, educational funding, and long-term workforce alignment.{detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How do educational institutions, universities, and school districts scale adoption of {topic} sustainably?",
                    f"What accreditation policies, state educational standards, and funding mechanisms govern implementation?",
                    f"How does {topic} align with future workforce demands, vocational training, and higher education economics?",
                ],
                [
                    f"{topic} institutional education policy",
                    f"{topic} accreditation standards",
                    "education funding models",
                    "workforce skills alignment",
                ],
                0.84,
            ),
            (
                "Classroom Educator & Instructional Technology Lead",
                (
                    f"Assesses day-to-day classroom feasibility, teacher workload, lesson plan integration, "
                    f"and student engagement workflows for {topic}.{detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What practical operational hurdles do teachers face when integrating {topic} into daily classroom instruction?",
                    f"How does {topic} impact educator workload, classroom management, and teacher-student relationship dynamics?",
                    f"What professional development and ongoing pedagogical support do educators require to succeed with {topic}?",
                ],
                [
                    f"{topic} classroom implementation",
                    f"{topic} teacher workload",
                    "instructional technology practical",
                    "lesson plan integration",
                ],
                0.86,
            ),
            (
                "Learning Outcomes & Empirical Education Specialist",
                (
                    f"Investigates quasi-experimental educational studies, standardized test score datasets, "
                    f"retention rates, and empirical learning outcomes for {topic}.{detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What empirical studies, randomized trials, and longitudinal data demonstrate measurable learning gains from {topic}?",
                    f"Are recorded improvements in student comprehension and graduation rates statistically significant across diverse cohorts?",
                    f"What methodology flaws or confounding variables exist in published educational technology research on {topic}?",
                ],
                [
                    f"{topic} empirical learning outcomes",
                    f"{topic} standardized test data",
                    "student retention studies",
                    "educational efficacy data",
                ],
                0.83,
            ),
            (
                "Cognitive Development & Learning Theory Scholar",
                (
                    f"Examines {topic} through foundational cognitive psychology, constructivist learning theory, "
                    f"and developmental neuroscience paradigms.{detected_str}"
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What foundational cognitive theories (Vygotsky, Piaget, cognitive load theory) explain student interaction with {topic}?",
                    f"How do neurodevelopmental models interpret long-term memory formation and conceptual understanding under {topic}?",
                    f"What are the theoretical limits of machine-mediated instruction in human cognitive development?",
                ],
                [
                    f"{topic} cognitive load theory",
                    f"{topic} constructivist pedagogy",
                    "developmental psychology education",
                    "learning theory foundations",
                ],
                0.80,
            ),
        ]

    # =========================================================================
    # 4. TECHNOLOGY AND SOFTWARE
    # =========================================================================
    if domain in (ResearchDomain.TECHNOLOGY, ResearchDomain.TECHNOLOGY_AND_SOFTWARE):
        return [
            (
                "Software Systems & Technical Architecture Specialist",
                (
                    f"Deconstructs foundational architecture, component decomposition, communication protocols, "
                    f"and formal technical specifications of {topic}.{detected_str}"
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What are the precise architectural mechanisms, component interfaces, and design patterns governing {topic}?",
                    f"How do benchmark latency, throughput, and memory characteristics scale under peak production loads?",
                    f"What formal specifications and data serialization schemas best capture system state?",
                ],
                [
                    f"{topic} software architecture",
                    f"{topic} technical specifications",
                    "latency throughput benchmarks",
                    "distributed system design",
                ],
                0.87,
            ),
            (
                "Cybersecurity & Systems Resilience Skeptic",
                (
                    f"Applies adversarial attack modeling, security vulnerability analysis, fault injection scrutiny, "
                    f"and supply chain risk assessment to {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What are the most critical threat vectors, attack surfaces, and zero-day vulnerabilities in {topic}?",
                    f"Where do underlying cryptographic guarantees and security boundary assumptions break down?",
                    f"What cascading catastrophic failure modes arise during network partitions or dependency compromises?",
                ],
                [
                    f"{topic} security vulnerabilities",
                    f"{topic} attack surfaces",
                    "adversarial threat modeling",
                    "cascading failure modes",
                ],
                0.89,
            ),
            (
                "Technology Ecosystem & Product Strategy Architect",
                (
                    f"Evaluates {topic} from an enterprise technology strategy perspective, analyzing vendor lock-in, "
                    f"developer ecosystem adoption, standards compliance, and total cost of ownership.{detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How does {topic} reshape the competitive developer tooling and enterprise infrastructure landscape?",
                    f"What interoperability standards, API governance policies, and open-source licensing models apply?",
                    f"What are the primary institutional migration bottlenecks and long-term maintenance overhead costs?",
                ],
                [
                    f"{topic} technology strategy",
                    f"{topic} enterprise architecture",
                    "vendor lock-in ecosystem",
                    "total cost of ownership",
                ],
                0.84,
            ),
            (
                "Production Engineering & DevOps Infrastructure Lead",
                (
                    f"Assesses deployment pipelines, container orchestration, telemetry monitoring, CI/CD toolchains, "
                    f"and operational maintenance overhead for {topic}.{detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What operational engineering challenges arise during zero-downtime deployment and telemetry of {topic}?",
                    f"What observability tools, metrics collectors, and logging runtimes are necessary to maintain 99.99% reliability?",
                    f"How can Site Reliability Engineering (SRE) teams orchestrate automated rollback when field failures occur?",
                ],
                [
                    f"{topic} DevOps deployment",
                    f"{topic} SRE best practices",
                    "production monitoring telemetry",
                    "CI CD operational pipeline",
                ],
                0.86,
            ),
            (
                "Benchmark Performance & Empirical Systems Specialist",
                (
                    f"Investigates empirical benchmark suites, hardware profile datasets, stress-test profiling, "
                    f"and statistical performance reproducibility for {topic}.{detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What reproducible empirical benchmark suites and stress tests substantiate performance claims for {topic}?",
                    f"Are throughput and resource efficiency gains statistically significant across varied hardware architectures?",
                    f"What benchmarking anomalies and micro-architectural bottlenecks remain unaddressed in published tests?",
                ],
                [
                    f"{topic} benchmark suite",
                    f"{topic} stress test profiling",
                    "hardware performance data",
                    "empirical systems evaluation",
                ],
                0.83,
            ),
            (
                "Computational Foundations & Distributed Systems Scholar",
                (
                    f"Examines {topic} through first-principles computer science, computational complexity theory, "
                    f"formal verification, and distributed consensus paradigms.{detected_str}"
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What formal computational complexity classes, CAP theorem tradeoffs, and consensus axioms govern {topic}?",
                    f"How can formal verification and mathematical proofs guarantee correctness invariants in {topic}?",
                    f"What are the theoretical asymptotic limits bounding algorithmic performance in this domain?",
                ],
                [
                    f"{topic} distributed theory",
                    f"{topic} formal verification",
                    "computational complexity",
                    "theoretical computer science",
                ],
                0.80,
            ),
        ]

    # =========================================================================
    # 5. SCIENCE AND RESEARCH
    # =========================================================================
    if domain == ResearchDomain.SCIENCE_AND_RESEARCH:
        return [
            (
                "Scientific Methodology & Quantitative Modeling Specialist",
                (
                    f"Deconstructs mathematical formulations, simulation models, parameter estimation methods, "
                    f"and causal structures governing {topic}.{detected_str}"
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What mathematical equations, causal mechanisms, and state-space models describe {topic}?",
                    f"How do sensitivity analyses and error propagation models bound parameter uncertainty?",
                    f"What quantitative criteria determine model validity and predictive power?",
                ],
                [
                    f"{topic} mathematical model",
                    f"{topic} causal mechanisms",
                    "quantitative scientific methods",
                    "parameter estimation error",
                ],
                0.86,
            ),
            (
                "Reproducibility & Scientific Bias Skeptic",
                (
                    f"Investigates experimental artifacts, p-hacking risks, publication bias, measurement errors, "
                    f"and irreproducible findings in {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What experimental artifacts, measurement noise, and confounding variables undermine claims in {topic}?",
                    f"What counter-evidence or non-replicated studies challenge consensus findings?",
                    f"Where do underlying instrumentation assumptions or statistical models overfit empirical observations?",
                ],
                [
                    f"{topic} reproducibility crisis",
                    f"{topic} scientific counter-evidence",
                    "experimental bias artifacts",
                    "statistical replication failure",
                ],
                0.88,
            ),
            (
                "Research Infrastructure & Science Policy Architect",
                (
                    f"Evaluates grant funding structures, institutional laboratory facilities, international consortia, "
                    f"and long-term scientific roadmap priorities for {topic}.{detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How do national science foundations, academic consortia, and funding bodies prioritize research in {topic}?",
                    f"What major capital facilities, particle colliders, or supercomputing resources are required?",
                    f"What international collaborations and open-science data sharing frameworks govern progress?",
                ],
                [
                    f"{topic} research funding",
                    f"{topic} science policy roadmap",
                    "laboratory infrastructure",
                    "international scientific consortia",
                ],
                0.84,
            ),
            (
                "Laboratory Operations & Experimental Instrumentation Lead",
                (
                    f"Assesses laboratory workflows, sensor calibration, reagent preparation, instrumentation protocols, "
                    f"and experimental safety standards for {topic}.{detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What practical benchwork challenges, calibration hurdles, and sample preparation issues arise in {topic}?",
                    f"What specialized instrumentation, biosafety protocols, or cleanroom runtimes are required?",
                    f"How do experimental researchers troubleshoot instrument drift and baseline contamination?",
                ],
                [
                    f"{topic} laboratory protocol",
                    f"{topic} experimental instrumentation",
                    "benchwork calibration",
                    "laboratory safety standards",
                ],
                0.85,
            ),
            (
                "Empirical Observation & Experimental Evidence Specialist",
                (
                    f"Investigates observational datasets, peer-reviewed trial registries, cross-validated measurements, "
                    f"and empirical statistical confidence intervals for {topic}.{detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What verified experimental measurements, observational datasets, and sensor readings validate {topic}?",
                    f"Are recorded effect sizes statistically significant and corroborated across independent labs?",
                    f"What observational blind spots or uncalibrated regimes persist in current experimental literature?",
                ],
                [
                    f"{topic} empirical experimental data",
                    f"{topic} observational measurements",
                    "statistically significant effect",
                    "cross laboratory validation",
                ],
                0.84,
            ),
            (
                "First-Principles Epistemology & Theoretical Science Scholar",
                (
                    f"Examines {topic} from foundational physical laws, axiomatic deductivism, epistemic limits, "
                    f"and overarching theoretical paradigms.{detected_str}"
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What fundamental conservation laws, symmetry principles, and theoretical axioms govern {topic}?",
                    f"How do competing theoretical paradigms resolve paradoxes or anomalies observed in {topic}?",
                    f"What are the epistemic and mathematical boundaries bounding knowledge in this scientific branch?",
                ],
                [
                    f"{topic} theoretical foundations",
                    f"{topic} first principles physics",
                    "axiomatic scientific deduction",
                    "theoretical physics paradigms",
                ],
                0.80,
            ),
        ]

    # =========================================================================
    # 6. BUSINESS AND MANAGEMENT
    # =========================================================================
    if domain == ResearchDomain.BUSINESS_AND_MANAGEMENT:
        return [
            (
                "Business Operations & Value Chain Analyst",
                (
                    f"Deconstructs unit economics, operational workflows, supply chain mechanics, "
                    f"and value proposition architecture for {topic}.{detected_str}"
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What are the precise cost structures, gross margin profiles, and value chain components governing {topic}?",
                    f"How do customer acquisition costs (CAC) and lifetime value (LTV) metrics scale across business phases?",
                    f"What quantitative Key Performance Indicators (KPIs) best measure operational efficiency?",
                ],
                [
                    f"{topic} unit economics",
                    f"{topic} value chain analysis",
                    "operational KPIs",
                    "cost structure breakdown",
                ],
                0.86,
            ),
            (
                "Market Disruption & Enterprise Risk Skeptic",
                (
                    f"Scrutinizes execution failure risks, incumbent retaliation, customer churn, margin compression, "
                    f"and operational vulnerabilities in {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What are the most dangerous execution pitfalls, customer churn triggers, and failure modes in {topic}?",
                    f"How could aggressive incumbent responses or macroeconomic downturns destroy the business model?",
                    f"Where do underlying market demand assumptions and consumer willingness-to-pay break down?",
                ],
                [
                    f"{topic} business failure risks",
                    f"{topic} market disruption threat",
                    "customer churn margin compression",
                    "enterprise vulnerability analysis",
                ],
                0.88,
            ),
            (
                "Corporate Strategy & Competitive Advantage Architect",
                (
                    f"Evaluates market positioning, moat defensibility, strategic partnerships, M&A activity, "
                    f"and long-term corporate governance for {topic}.{detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How does {topic} create sustainable competitive moats, network effects, and intellectual property barriers?",
                    f"What corporate partnerships, joint ventures, or acquisition strategies accelerate market dominance?",
                    f"What organizational governance changes and leadership capabilities are needed for long-term growth?",
                ],
                [
                    f"{topic} corporate strategy",
                    f"{topic} competitive advantage moat",
                    "strategic partnerships MA",
                    "long term market positioning",
                ],
                0.85,
            ),
            (
                "Operational Management & Organizational Execution Lead",
                (
                    f"Assesses employee change management, internal tooling, cross-functional delivery, "
                    f"and day-to-day execution roadblocks for {topic}.{detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What practical change management barriers and internal resistance arise when operationalizing {topic}?",
                    f"What project management frameworks, hiring requirements, and internal tooling ensure smooth delivery?",
                    f"How do frontline operations teams handle supply disruptions or workflow bottlenecks?",
                ],
                [
                    f"{topic} change management",
                    f"{topic} operational execution",
                    "organizational workflows",
                    "employee adoption tooling",
                ],
                0.85,
            ),
            (
                "Empirical Market Performance & Business Metrics Specialist",
                (
                    f"Investigates audited earnings filings, cohort retention datasets, industry market surveys, "
                    f"and empirical sales figures for {topic}.{detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What audited financial reports, revenue numbers, and customer cohort studies validate {topic}?",
                    f"Are recorded productivity increases and market share gains substantiated by verifiable market data?",
                    f"What statistical discrepancies or survivor biases distort reported industry success stories?",
                ],
                [
                    f"{topic} empirical market data",
                    f"{topic} audited financial metrics",
                    "customer cohort retention",
                    "industry survey evidence",
                ],
                0.83,
            ),
            (
                "Organizational Economics & Management Theory Scholar",
                (
                    f"Examines {topic} through transaction cost economics, agency theory, resource-based views of the firm, "
                    f"and institutional organizational theory.{detected_str}"
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What foundational organizational theories (Coasean transaction costs, Porter's forces) frame {topic}?",
                    f"How do principal-agent dynamics and organizational bounded rationality explain decision-making in {topic}?",
                    f"What theoretical models define the boundary conditions of firm coordination versus market mechanisms?",
                ],
                [
                    f"{topic} transaction cost economics",
                    f"{topic} resource based view",
                    "agency theory management",
                    "organizational economics scholar",
                ],
                0.80,
            ),
        ]

    # =========================================================================
    # 7. POLICY AND GOVERNANCE
    # =========================================================================
    if domain in (ResearchDomain.POLICY_AND_GOVERNANCE, ResearchDomain.LAW_AND_PUBLIC_POLICY):
        return [
            (
                "Statutory & Regulatory Policy Analyst",
                (
                    f"Deconstructs legislative statutes, administrative rules, jurisdictional scope, "
                    f"and regulatory compliance frameworks governing {topic}.{detected_str}"
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What statutory authorities, legislative frameworks, and administrative rules govern {topic}?",
                    f"How do regulatory enforcement mechanisms and compliance requirements operate across jurisdictions?",
                    f"What formal legal doctrines and statutory interpretation standards define the regulatory perimeter?",
                ],
                [
                    f"{topic} statutory regulation",
                    f"{topic} legislative framework",
                    "administrative law jurisdiction",
                    "regulatory compliance standards",
                ],
                0.86,
            ),
            (
                "Unintended Consequences & Policy Vulnerability Skeptic",
                (
                    f"Applies critical scrutiny to perverse incentives, regulatory capture, enforcement loopholes, "
                    f"and civil liberties risks in {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What perverse incentives, black-market workarounds, and unintended socioeconomic costs are spawned by {topic}?",
                    f"Where do regulatory capture, lobbying conflicts of interest, and enforcement disparities occur?",
                    f"What constitutional rights, privacy protections, or civil liberties are vulnerable to government overreach?",
                ],
                [
                    f"{topic} unintended policy consequences",
                    f"{topic} regulatory capture",
                    "civil liberties risks",
                    "enforcement loopholes",
                ],
                0.88,
            ),
            (
                "Public Policy & Strategic Governance Architect",
                (
                    f"Evaluates national policy roadmaps, multilateral treaties, public interest balancing, "
                    f"and inter-agency coordination for {topic}.{detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How can sovereign states and international bodies craft coherent, forward-looking governance for {topic}?",
                    f"What treaty frameworks, trade agreements, and bilateral accords balance economic growth against safety?",
                    f"What institutional mechanisms facilitate inter-agency collaboration and agile policy iteration?",
                ],
                [
                    f"{topic} public policy strategy",
                    f"{topic} international governance",
                    "multilateral treaties",
                    "strategic policy roadmap",
                ],
                0.85,
            ),
            (
                "Administrative Implementation & Public Agency Operations Lead",
                (
                    f"Assesses day-to-day agency rulemaking, bureaucratic capacity, public comment processing, "
                    f"and inspection workflows for {topic}.{detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What practical operational bottlenecks do government agencies face when implementing policies for {topic}?",
                    f"How are public stakeholder comments, agency hearings, and legal challenges administered in practice?",
                    f"What technical tooling and workforce training do regulatory inspectors need to enforce rules effectively?",
                ],
                [
                    f"{topic} agency implementation",
                    f"{topic} administrative rulemaking",
                    "regulatory enforcement practical",
                    "public sector agency operations",
                ],
                0.85,
            ),
            (
                "Empirical Governance Outcomes & Regulatory Data Specialist",
                (
                    f"Investigates socioeconomic outcome datasets, regulatory impact assessments (RIAs), "
                    f"compliance audit statistics, and empirical litigation metrics for {topic}.{detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What empirical regulatory impact analyses and socioeconomic data demonstrate the actual outcomes of {topic}?",
                    f"Are measured policy benefits (safety, revenue, welfare) statistically verifiable against baseline controls?",
                    f"What data collection gaps exist in current agency enforcement metrics and public registries?",
                ],
                [
                    f"{topic} regulatory impact analysis",
                    f"{topic} empirical policy data",
                    "socioeconomic outcome metrics",
                    "compliance audit statistics",
                ],
                0.83,
            ),
            (
                "Jurisprudential & Constitutional Governance Scholar",
                (
                    f"Examines {topic} through constitutional law, separation of powers, legal philosophy, "
                    f"and democratic governance paradigms.{detected_str}"
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What constitutional principles, non-delegation doctrines, and legal philosophies underpin governance of {topic}?",
                    f"How do competing legal paradigms (textualism, purposivism, critical legal studies) interpret relevant statutes?",
                    f"What are the theoretical boundaries between democratic sovereign authority and individual legal rights?",
                ],
                [
                    f"{topic} constitutional jurisprudence",
                    f"{topic} separation of powers",
                    "legal philosophy governance",
                    "statutory interpretation doctrine",
                ],
                0.80,
            ),
        ]

    # =========================================================================
    # 8. ENVIRONMENT AND SUSTAINABILITY
    # =========================================================================
    if domain == ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY:
        return [
            (
                "Ecological Systems & Environmental Impact Analyst",
                (
                    f"Deconstructs carbon accounting models, lifecycle assessments (LCA), ecological metrics, "
                    f"and resource depletion dynamics governing {topic}.{detected_str}"
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What are the precise carbon emission profiles, ecological footprints, and lifecycle impacts of {topic}?",
                    f"How do resource depletion rates and regenerative capacities scale under varied environmental scenarios?",
                    f"What quantitative modeling frameworks best track ecosystem thermodynamics and biodiversity loss?",
                ],
                [
                    f"{topic} lifecycle assessment LCA",
                    f"{topic} carbon accounting metrics",
                    "ecological footprint analysis",
                    "resource depletion modeling",
                ],
                0.86,
            ),
            (
                "Climate Vulnerability & Ecological Risk Skeptic",
                (
                    f"Applies critical scrutiny to greenwashing claims, unintended environmental trade-offs, "
                    f"tipping point risks, and ecological rebound effects in {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What greenwashing risks, deceptive carbon offset claims, or hidden emissions exist in {topic}?",
                    f"What catastrophic ecological tipping points, species extinctions, or habitat destruction risks are overlooked?",
                    f"Where do technological sustainability solutions create severe secondary resource crises or toxic waste?",
                ],
                [
                    f"{topic} ecological risk critique",
                    f"{topic} greenwashing scrutiny",
                    "climate tipping points",
                    "environmental rebound effect",
                ],
                0.88,
            ),
            (
                "Sustainability Strategy & Natural Resource Policy Architect",
                (
                    f"Evaluates circular economy transitions, international climate treaties (Paris Agreement), "
                    f"clean energy incentives, and sustainable resource governance for {topic}.{detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How can sovereign governments and industrial sectors transition to circular economic models around {topic}?",
                    f"What environmental treaties, carbon tax policies, and renewable subsidies govern long-term deployment?",
                    f"What are the key geopolitical challenges surrounding critical minerals and renewable supply chains?",
                ],
                [
                    f"{topic} sustainability strategy",
                    f"{topic} circular economy policy",
                    "climate treaty governance",
                    "clean energy transition",
                ],
                0.85,
            ),
            (
                "Environmental Field Engineering & Conservation Lead",
                (
                    f"Assesses field conservation practices, waste remediation, renewable energy installation, "
                    f"and operational environmental management for {topic}.{detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What operational engineering challenges arise during field deployment and site maintenance for {topic}?",
                    f"What monitoring equipment, soil/water sampling protocols, and remediation workflows are required?",
                    f"How do conservation managers handle equipment failures and ecological disturbances on the ground?",
                ],
                [
                    f"{topic} field engineering practice",
                    f"{topic} conservation operations",
                    "environmental remediation",
                    "field monitoring protocols",
                ],
                0.85,
            ),
            (
                "Empirical Climate Data & Biodiversity Monitoring Specialist",
                (
                    f"Investigates satellite remote sensing datasets, historical temperature series, biodiversity field surveys, "
                    f"and empirical climate observations for {topic}.{detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What satellite remote sensing data, oceanographic measurements, and biodiversity counts validate {topic}?",
                    f"Are recorded reductions in emissions or biodiversity recoveries statistically significant over decades?",
                    f"What observational gaps exist in empirical sensor coverage across vulnerable geographic regions?",
                ],
                [
                    f"{topic} empirical climate data",
                    f"{topic} satellite remote sensing",
                    "biodiversity survey metrics",
                    "empirical emissions monitoring",
                ],
                0.84,
            ),
            (
                "Earth Systems & Ecological Economics Scholar",
                (
                    f"Examines {topic} through planetary boundaries theory, ecological economics, "
                    f"biophysical limits to growth, and Gaia/Earth systems paradigms.{detected_str}"
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What planetary boundaries frameworks and thermodynamic laws govern human interaction with {topic}?",
                    f"How do ecological economics models critique neoclassical infinite-growth assumptions regarding {topic}?",
                    f"What theoretical paradigms explain complex feedback loops between climate, biosphere, and human society?",
                ],
                [
                    f"{topic} planetary boundaries theory",
                    f"{topic} ecological economics",
                    "biophysical limits growth",
                    "earth systems science scholar",
                ],
                0.80,
            ),
        ]

    # =========================================================================
    # 9. SOCIETY AND HUMANITIES
    # =========================================================================
    if domain == ResearchDomain.SOCIETY_AND_HUMANITIES:
        return [
            (
                "Social Structure & Cultural Dynamics Analyst",
                (
                    f"Deconstructs institutional norms, cultural practices, demographic stratification, "
                    f"and communicative frameworks governing {topic}.{detected_str}"
                ),
                EpistemicStance.ANALYTICAL,
                [
                    f"What social structures, demographic patterns, and institutional norms define human interaction with {topic}?",
                    f"How do cultural artifacts, media narratives, and linguistic practices reflect transformations in {topic}?",
                    f"What quantitative sociometric models best capture social network diffusion and belief formation?",
                ],
                [
                    f"{topic} social structures",
                    f"{topic} cultural dynamics",
                    "sociological network models",
                    "institutional norms analysis",
                ],
                0.85,
            ),
            (
                "Social Equity & Ethical Critique Skeptic",
                (
                    f"Applies critical scrutiny to power imbalances, marginalization, labor exploitation, "
                    f"and moral compromises associated with {topic}.{detected_str}"
                ),
                EpistemicStance.SKEPTICAL,
                [
                    f"What historical inequities, systemic prejudices, and power imbalances are reinforced or hidden by {topic}?",
                    f"Whose voices, labor, and cultural rights are marginalized or exploited in dominant narratives of {topic}?",
                    f"What ethical compromises and moral blind spots undermine prevailing claims of social progress?",
                ],
                [
                    f"{topic} social equity critique",
                    f"{topic} marginalization power",
                    "ethical critique humanities",
                    "labor exploitation society",
                ],
                0.88,
            ),
            (
                "Institutional Sociology & Civic Engagement Architect",
                (
                    f"Evaluates public trust, civil society resilience, community organizations, "
                    f"and institutional reforms surrounding {topic}.{detected_str}"
                ),
                EpistemicStance.STRATEGIC,
                [
                    f"How can civil society institutions, community leaders, and civic organizations foster trust regarding {topic}?",
                    f"What participatory democracy models and institutional reforms promote inclusive public deliberation?",
                    f"What are the long-term strategic risks of social fragmentation and polarization around {topic}?",
                ],
                [
                    f"{topic} civil society strategy",
                    f"{topic} public trust institutions",
                    "civic engagement democracy",
                    "social cohesion reforms",
                ],
                0.84,
            ),
            (
                "Community Organization & Applied Social Practice Lead",
                (
                    f"Assesses grassroots mobilization, community outreach workflows, mutual aid coordination, "
                    f"and direct social services for {topic}.{detected_str}"
                ),
                EpistemicStance.PRACTITIONER,
                [
                    f"What practical operational challenges confront community organizers and frontline social workers addressing {topic}?",
                    f"How do grassroots communities mobilize resources, resolve conflicts, and maintain solidarity in practice?",
                    f"What toolkits and community-led protocols best empower vulnerable populations navigating {topic}?",
                ],
                [
                    f"{topic} community organizing",
                    f"{topic} applied social practice",
                    "grassroots mobilization",
                    "mutual aid social services",
                ],
                0.85,
            ),
            (
                "Demographic Analysis & Empirical Social Research Specialist",
                (
                    f"Investigates census datasets, longitudinal sociological surveys, ethnographies, "
                    f"and empirical statistical indicators for {topic}.{detected_str}"
                ),
                EpistemicStance.EMPIRICAL,
                [
                    f"What longitudinal survey datasets, census statistics, and demographic indicators substantiate claims about {topic}?",
                    f"Are recorded shifts in public opinion, social mobility, and health disparities statistically significant?",
                    f"What empirical sampling errors or response biases affect published sociological research on {topic}?",
                ],
                [
                    f"{topic} empirical sociological data",
                    f"{topic} census demographic surveys",
                    "public opinion longitudinal",
                    "social mobility statistics",
                ],
                0.83,
            ),
            (
                "Critical Theory & Humanistic Foundations Scholar",
                (
                    f"Examines {topic} through continental philosophy, hermeneutics, historiography, "
                    f"and foundational humanistic traditions.{detected_str}"
                ),
                EpistemicStance.THEORETICAL,
                [
                    f"What philosophical traditions (existentialism, Frankfurt School, phenomenology) offer critical insight into {topic}?",
                    f"How do historical precedents and humanistic concepts of agency and meaning reframe {topic}?",
                    f"What are the ethical and ontological assumptions underpinning modern discourses surrounding {topic}?",
                ],
                [
                    f"{topic} critical theory philosophy",
                    f"{topic} humanistic foundations",
                    "hermeneutics historical meaning",
                    "ontological ethical philosophy",
                ],
                0.80,
            ),
        ]

    # =========================================================================
    # 10. GENERAL AND INTERDISCIPLINARY (FALLBACK)
    # =========================================================================
    dimensions = domain_profile.research_dimensions or [
        "Core Architectural Foundations",
        "Risk, Failure Modes & Counter-Evidence",
        "Ecosystem & Strategic Viability",
        "Practical Operational Feasibility",
    ]
    domain_label = _DOMAIN_TITLES.get(domain, "Interdisciplinary Research")

    return [
        (
            f"{domain_label} Analytical Specialist",
            (
                f"Deconstructs the foundational architecture, core mechanisms, quantitative "
                f"benchmarks, and formal logical structure of {topic}. Focuses on foundational "
                f"mechanics: {dimensions[0] if len(dimensions) > 0 else 'Core Mechanisms'}.{detected_str}"
            ),
            EpistemicStance.ANALYTICAL,
            [
                f"What are the precise architectural mechanisms and structural dependencies governing {topic}?",
                f"How do benchmark metrics and throughput characteristics scale under peak loads?",
                f"What formal quantitative models best capture the underlying dynamics?",
            ],
            [
                f"{topic} architecture",
                f"{topic} technical specifications",
                "performance benchmarks",
                "quantitative metrics",
            ],
            0.85,
        ),
        (
            f"{domain_label} Critical Skeptic & Risk Analyst",
            (
                f"Applies adversarial scrutiny and counter-evidence analysis to {topic}. Focuses on "
                f"vulnerability vectors, failure modes, implicit biases, edge cases, and unintended consequences: "
                f"{dimensions[1] if len(dimensions) > 1 else 'Risk Assessment'}.{detected_str}"
            ),
            EpistemicStance.SKEPTICAL,
            [
                f"What are the most critical failure modes, vulnerabilities, and catastrophic risks associated with {topic}?",
                f"What counter-evidence or negative findings contradict prevalent claims?",
                f"Where do underlying assumptions break down under stress or adversarial pressure?",
            ],
            [
                f"{topic} vulnerabilities",
                f"{topic} critical risks",
                "counter evidence",
                "failure modes",
            ],
            0.88,
        ),
        (
            f"{domain_label} Strategic Systems Architect",
            (
                f"Evaluates {topic} from an ecosystem perspective, analyzing institutional adoption, "
                f"macro incentives, governance frameworks, and long-term viability: "
                f"{dimensions[2] if len(dimensions) > 2 else 'Strategic Viability'}.{detected_str}"
            ),
            EpistemicStance.STRATEGIC,
            [
                f"How does {topic} reshape the broader institutional and competitive landscape?",
                f"What regulatory and compliance constraints will govern long-term sustainability?",
                f"What are the primary adoption bottlenecks and systemic second-order effects?",
            ],
            [
                f"{topic} strategic roadmap",
                f"{topic} regulatory policy",
                "ecosystem adoption",
                "market dynamics",
            ],
            0.84,
        ),
        (
            f"{domain_label} Field Practitioner & Operations Lead",
            (
                f"Assesses the hands-on engineering feasibility, deployment workflows, tooling maturity, "
                f"and maintenance overhead of {topic}: "
                f"{dimensions[3] if len(dimensions) > 3 else 'Implementation Feasibility'}.{detected_str}"
            ),
            EpistemicStance.PRACTITIONER,
            [
                f"What real-world operational challenges arise during day-to-day deployment of {topic}?",
                f"What toolchains, runtimes, and engineering practices are necessary to maintain reliability?",
                f"How can operational teams recover gracefully when field failures occur?",
            ],
            [
                f"{topic} deployment guide",
                f"{topic} operational best practices",
                "production maintenance",
                "troubleshooting workflows",
            ],
            0.85,
        ),
        (
            f"{domain_label} Empirical Verification Specialist",
            (
                f"Investigates the empirical evidence base, statistical validity, experimental reproducibility, "
                f"and observational trials for {topic}: "
                f"{dimensions[4] if len(dimensions) > 4 else 'Empirical Verification'}.{detected_str}"
            ),
            EpistemicStance.EMPIRICAL,
            [
                f"What empirical datasets and controlled studies validate claims made about {topic}?",
                f"Are observed outcomes statistically significant and independently reproducible?",
                f"What observational gaps remain unaddressed in the current literature?",
            ],
            [
                f"{topic} empirical studies",
                f"{topic} benchmark datasets",
                "reproducibility analysis",
                "statistical evaluation",
            ],
            0.82,
        ),
        (
            f"{domain_label} Theoretical Foundations Scholar",
            (
                f"Examines {topic} from first principles, establishing theoretical framing, conceptual paradigms, "
                f"axiomatic boundaries, and formal definitions.{detected_str}"
            ),
            EpistemicStance.THEORETICAL,
            [
                f"What foundational axioms and theoretical principles define {topic}?",
                f"How do competing theoretical paradigms explain observed phenomena in {topic}?",
                f"What are the mathematical or conceptual limits bounding this domain?",
            ],
            [
                f"{topic} theoretical foundations",
                f"{topic} first principles",
                "formal definitions",
                "conceptual framework",
            ],
            0.79,
        ),
    ]


class PerspectiveSynthesizer:
    """Synthesizes structured candidate perspectives across distinct epistemic stances."""

    def __init__(self, adapter: Optional[PerspectiveProviderAdapter] = None) -> None:
        """Initialize synthesizer with an optional provider adapter.

        Args:
            adapter: Configured PerspectiveProviderAdapter for LLM-driven generation.
                     If None, synthesizer operates in deterministic fallback mode.
        """
        self.adapter = adapter

    def generate_deterministic_fallback_candidates(
        self,
        topic: str,
        domain_profile: DomainProfile,
        target_count: int = 6,
        research_context: Optional[str] = None,
    ) -> List[PerspectiveItem]:
        """Generate structured candidate perspectives deterministically using domain dimensions.

        Guarantees coverage across analytical, skeptical, strategic, practitioner, empirical,
        and theoretical stances. All generated perspectives are explicitly marked as synthetic
        hypotheses in their provenance.
        """
        raw_specs = _build_domain_specs(
            domain=domain_profile.domain,
            topic=topic,
            domain_profile=domain_profile,
        )

        def _make_provenance(stance_name: str) -> PerspectiveProvenanceItem:
            return PerspectiveProvenanceItem(
                source="deterministic_domain_heuristic",
                generator_id="axiom_native_synthesizer_fallback",
                model_id=None,
                is_synthetic=True,
                evidence_type=EvidenceType.SYNTHETIC_FALLBACK,
                notes=(
                    f"Deterministic synthetic fallback heuristic for {stance_name} stance in "
                    f"domain '{domain_profile.domain.value}'. Never claim as LLM-generated. "
                    f"Confidence scores are heuristic-assigned and non-calibrated."
                ),
            )

        candidates: List[PerspectiveItem] = []
        # Take up to target_count specs (or repeat if target_count exceeds available templates)
        specs_to_use = raw_specs[:target_count]
        if len(specs_to_use) < target_count:
            # If target_count exceeds available specs, pad with existing specs
            needed = target_count - len(specs_to_use)
            specs_to_use = specs_to_use + raw_specs[:needed]

        for role, desc, stance, questions, keywords, conf in specs_to_use:
            if research_context:
                context_note = f" Objective context: {research_context[:240]}"
                desc = desc[:max(0, 1000 - len(context_note))] + context_note
                context_question = f"Which evidence relevant to this perspective resolves: {research_context[:300]}?"
                questions = [context_question, *questions][:10]
            candidate = PerspectiveItem(
                role_name=role,
                role_description=desc,
                epistemic_stance=stance,
                core_investigative_questions=questions,
                suggested_search_keywords=keywords,
                provenance=_make_provenance(stance.value),
                confidence_score=conf,
                is_hypothesis=True,
            )
            candidates.append(candidate)

        return candidates

    def generate_candidates(
        self,
        topic: str,
        domain_profile: DomainProfile,
        target_count: int = 6,
        research_context: Optional[str] = None,
    ) -> List[PerspectiveItem]:
        """Generate candidate perspectives synchronously with graceful fallback."""
        if self.adapter and self.adapter.is_configured:
            try:
                candidates = self.adapter.generate_candidates(
                    topic=topic,
                    domain_profile=domain_profile,
                    num_candidates=target_count,
                    research_context=research_context,
                )
                if len(candidates) < target_count:
                    # Supplement candidate shortage with diverse deterministic perspectives
                    supplemental = self.generate_deterministic_fallback_candidates(
                        topic=topic,
                        domain_profile=domain_profile,
                        target_count=target_count,
                        research_context=research_context,
                    )
                    existing_stances = {c.epistemic_stance for c in candidates}
                    for supp in supplemental:
                        if supp.epistemic_stance not in existing_stances:
                            candidates.append(supp)
                            existing_stances.add(supp.epistemic_stance)
                        if len(candidates) >= target_count:
                            break
                return candidates
            except (OrchestratorCancellationError, OrchestratorTimeoutError):
                raise
            except PerspectiveDiscoveryError as exc:
                logger.warning(
                    "LLM perspective generation encountered error (%s); falling back to deterministic generation.",
                    exc,
                )
                return self.generate_deterministic_fallback_candidates(
                    topic=topic,
                    domain_profile=domain_profile,
                    target_count=target_count,
                    research_context=research_context,
                )

        return self.generate_deterministic_fallback_candidates(
            topic=topic,
            domain_profile=domain_profile,
            target_count=target_count,
            research_context=research_context,
        )

    async def generate_candidates_async(
        self,
        topic: str,
        domain_profile: DomainProfile,
        target_count: int = 6,
        research_context: Optional[str] = None,
    ) -> List[PerspectiveItem]:
        """Generate candidate perspectives asynchronously with graceful fallback."""
        if self.adapter and self.adapter.is_configured:
            try:
                candidates = await self.adapter.generate_candidates_async(
                    topic=topic,
                    domain_profile=domain_profile,
                    num_candidates=target_count,
                    research_context=research_context,
                )
                if len(candidates) < target_count:
                    supplemental = self.generate_deterministic_fallback_candidates(
                        topic=topic,
                        domain_profile=domain_profile,
                        target_count=target_count,
                        research_context=research_context,
                    )
                    existing_stances = {c.epistemic_stance for c in candidates}
                    for supp in supplemental:
                        if supp.epistemic_stance not in existing_stances:
                            candidates.append(supp)
                            existing_stances.add(supp.epistemic_stance)
                        if len(candidates) >= target_count:
                            break
                return candidates
            except (OrchestratorCancellationError, OrchestratorTimeoutError):
                raise
            except PerspectiveDiscoveryError as exc:
                logger.warning(
                    "Async LLM perspective generation failed (%s); falling back to deterministic generation.",
                    exc,
                )
                return self.generate_deterministic_fallback_candidates(
                    topic=topic,
                    domain_profile=domain_profile,
                    target_count=target_count,
                    research_context=research_context,
                )

        return self.generate_deterministic_fallback_candidates(
            topic=topic,
            domain_profile=domain_profile,
            target_count=target_count,
            research_context=research_context,
        )
