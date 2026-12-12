'use client'

import { useState } from 'react'
import Link from 'next/link'
import { CardSpotlight } from '@/components/ui/CardSpotlight'
import {
  ArrowDownRight,
  ArrowRight,
  ArrowUpRight,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  Circle,
  Database,
  FileCheck2,
  FileText,
  Fingerprint,
  FlaskConical,
  Layers3,
  Menu,
  Network,
  Orbit,
  Search,
  ShieldCheck,
  Sparkles,
  X,
} from 'lucide-react'

const capabilities = [
  {
    title: 'Deep Multi-Source Investigation',
    text: 'Autonomously explore complex research questions across multiple sources, discovering relevant information and gathering supporting evidence.',
    points: ['Autonomous topic exploration', 'Multi-source discovery', 'Relevant evidence gathering', 'Structured investigation'],
  },
  {
    title: 'Citation-Backed Reports',
    text: 'Transform research findings into structured, readable reports with traceable claims and verifiable inline citations.',
    points: ['Structured research reports', 'Inline source citations', 'Evidence-linked findings', 'Citation traceability'],
  },
  {
    title: 'Knowledge & Document Retrieval',
    text: 'Bring your own research materials into AXIOM and retrieve relevant knowledge from uploaded documents alongside web research.',
    points: ['PDF document ingestion', 'Notes and file retrieval', 'Contextual document queries', 'Combined web and document research'],
  },
  {
    title: 'Organized Workspaces',
    text: 'Keep research projects, investigations, artifacts and research history organized in dedicated workspaces.',
    points: ['Project separation', 'Organized investigations', 'Research artifact management', 'Accessible research history'],
  },
]

const workflow = [
  { n: '01', title: 'Define', text: 'Frame the question and set the scope.', icon: Search, detail: 'Research question' },
  { n: '02', title: 'Investigate', text: 'Discover relevant sources across domains.', icon: Network, detail: 'Source discovery' },
  { n: '03', title: 'Analyze', text: 'Compare evidence and connect findings.', icon: Layers3, detail: 'Cross-source analysis' },
  { n: '04', title: 'Verify', text: 'Trace every claim back to its evidence.', icon: FileCheck2, detail: 'Citation integrity' },
  { n: '05', title: 'Deliver', text: 'Build a clear, structured research output.', icon: FileText, detail: 'Research report' },
]

const steps = [
  ['Research question analysis', 'Clarifying scope and intent', 'done'],
  ['Search strategy generation', 'Building a multi-source query', 'done'],
  ['Source discovery', 'Reviewing 48 candidate sources', 'done'],
  ['Source evaluation', 'Assessing relevance and quality', 'active'],
  ['Evidence extraction', 'Collecting supporting passages', 'pending'],
  ['Cross-source analysis', 'Comparing findings and methods', 'pending'],
  ['Synthesis generation', 'Structuring evidence-backed insights', 'pending'],
  ['Citation verification', 'Checking claim-to-source links', 'pending'],
]

const features = [
  { icon: Orbit, n: '01', title: 'Autonomous research', text: 'Investigate complex questions through structured, multi-step research workflows.', visual: 'pipeline' },
  { icon: Fingerprint, n: '02', title: 'Evidence-backed synthesis', text: 'Turn multiple sources into coherent insights with contextual citations.', visual: 'synthesis' },
  { icon: ShieldCheck, n: '03', title: 'Citation integrity', text: 'Keep claims traceable to their underlying evidence and sources.', visual: 'verify' },
  { icon: Database, n: '04', title: 'Multi-source intelligence', text: 'Bring papers, publications and technical documentation together.', visual: 'sources' },
  { icon: Layers3, n: '05', title: 'A workspace built for research', text: 'Organize investigations, findings and outputs in one considered place.', visual: 'workspace' },
  { icon: FlaskConical, n: '06', title: 'Research at scale', text: 'Support demanding research workflows with structured synthesis.', visual: 'scale' },
]

function Mark({ small = false }: { small?: boolean }) {
  return (
    <span className={`brand-mark${small ? ' brand-mark-small' : ''}`} aria-hidden="true">
      <svg viewBox="0 0 36 36" fill="none">
        <path d="M18 4 32 30H4L18 4Z" stroke="currentColor" strokeWidth="1.4" />
        <path d="m18 13 9 17H9l9-17Z" stroke="currentColor" strokeWidth="1.1" />
        <path d="M18 13v17" stroke="currentColor" strokeWidth="1" opacity=".55" />
      </svg>
    </span>
  )
}

function Eyebrow({ children }: { children: React.ReactNode }) {
  return (
    <div className="section-eyebrow">
      <span className="eyebrow-line" />
      {children}
    </div>
  )
}

export function AxiomLanding() {
  const [menuOpen, setMenuOpen] = useState(false)
  const closeMenu = () => setMenuOpen(false)

  return (
    <main id="home" className="site-shell">
      <div className="ambient ambient-cyan" aria-hidden="true" />
      <div className="ambient ambient-amber" aria-hidden="true" />
      <div className="grain" aria-hidden="true" />
      <header className="topbar-wrap">
        <nav className="topbar" aria-label="Main navigation">
          <a className="brand" href="#home" aria-label="Axiom home" onClick={closeMenu}>
            <Mark />
            <span className="brand-word">AXIOM</span>
            <span className="brand-divider" />
            <span className="brand-caption">RESEARCH INTELLIGENCE</span>
          </a>
          <button
            className="menu-toggle"
            aria-label={menuOpen ? 'Close navigation' : 'Open navigation'}
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen(!menuOpen)}
          >
            {menuOpen ? <X /> : <Menu />}
          </button>
          <div className={`nav-links${menuOpen ? ' nav-links-open' : ''}`}>
            <a href="#home" onClick={closeMenu}>Overview</a>
            <a href="#workflow" onClick={closeMenu}>Workflow</a>
            <a href="#capabilities" onClick={closeMenu}>Capabilities</a>
            <a href="#pricing" onClick={closeMenu}>Pricing</a>
            <Link className="nav-cta" href="/login" onClick={closeMenu}>
              Explore AXIOM <ArrowUpRight size={14} />
            </Link>
          </div>
        </nav>
      </header>

      <section className="hero" aria-labelledby="hero-title">
        <div className="hero-light" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <div className="hero-content">
          <div className="hero-badge">
            <span className="status-dot" /> AUTONOMOUS RESEARCH &amp; SYNTHESIS
          </div>
          <h1 id="hero-title">
            Research intelligence<br />
            <span>you can verify</span> in real time.
          </h1>
          <p className="hero-copy">
            Autonomous multi-source synthesis and citation-backed reports in one calm workspace—so you can investigate with speed and scale with confidence.
          </p>
          <div className="hero-actions">
            <Link className="button-primary" href="/login">
              Explore the workspace <ArrowRight size={16} />
            </Link>
            <a className="button-secondary" href="#capabilities">
              See capabilities <ArrowDownRight size={16} />
            </a>
          </div>
          <div className="hero-footnote">
            <span className="footnote-rule" />A more considered way to move from question to evidence.
          </div>
        </div>
        <div className="hero-index" aria-hidden="true">
          <span>01</span>
          <i /> RESEARCH, RECONSIDERED
        </div>
      </section>

      <section id="capabilities" className="audience-section section-pad" aria-labelledby="capabilities-title">
        <div className="audience-heading">
          <Eyebrow>CORE CAPABILITIES</Eyebrow>
          <h2 id="capabilities-title">
            Research intelligence<br />
            <span className="serif-accent">in one workspace.</span>
          </h2>
        </div>
        <div className="audience-grid">
          {capabilities.map((item, index) => (
            <CardSpotlight key={item.title} className="audience-card border border-white/[0.08] rounded-2xl bg-[#0B0E14]/90 p-6">
              <article className="audience-card-content relative z-20" aria-label={item.title}>
                <div className="audience-card-top">
                  <span className="capability-kicker">CAPABILITY</span>
                  <span>0{index + 1}</span>
                </div>
                <h3>{item.title}</h3>
                <p>{item.text}</p>
                <ul className="card-tags" aria-label={`${item.title} key features`}>
                  {item.points.map((point) => (
                    <li key={point}>
                      <Check className="capability-check" size={12} aria-hidden="true" />
                      {point}
                    </li>
                  ))}
                </ul>
              </article>
            </CardSpotlight>
          ))}
        </div>
      </section>

      <section id="workflow" className="workflow-section section-pad">
        <div className="section-heading">
          <Eyebrow>THE RESEARCH WORKFLOW</Eyebrow>
          <h2>
            From research question<br />
            to <span className="serif-accent">verified insight.</span>
          </h2>
          <p>
            AXIOM orchestrates research across sources, organizes evidence and transforms investigations into structured, traceable findings.
          </p>
        </div>
        <div className="workflow-track">
          {workflow.map(({ n, title, text, icon: Icon, detail }, i) => (
            <article className="workflow-step" key={n}>
              <div className="workflow-top">
                <span>{n}</span>
                <div className="workflow-icon">
                  <Icon size={18} />
                </div>
              </div>
              {i < workflow.length - 1 && <span className="workflow-connector" aria-hidden="true" />}
              <h3>{title}</h3>
              <p>{text}</p>
              <div className="workflow-detail">
                <span className="detail-dot" />
                {detail}
              </div>
            </article>
          ))}
        </div>
      </section>

      <section id="workspace" className="showcase-section section-pad">
        <div className="showcase-heading">
          <div>
            <Eyebrow>INSIDE AN INVESTIGATION</Eyebrow>
            <h2>
              Every source.<br />
              <span className="serif-accent">Every insight.</span>
            </h2>
          </div>
          <p>Follow the research process as it unfolds, from discovery and analysis to citation-backed synthesis.</p>
        </div>
        <div className="app-frame">
          <div className="app-topbar">
            <div className="app-brand">
              <Mark small />
              <span>AXIOM</span>
              <i>/</i>
              <span className="app-workspace-name">Research workspace</span>
            </div>
            <div className="app-title">
              Emerging AI Systems in Scientific Discovery <span className="app-status"><i /> IN PROGRESS</span>
            </div>
            <div className="app-top-actions">
              <span>•••</span>
              <div className="avatar">R</div>
            </div>
          </div>
          <div className="app-body">
            <aside className="progress-panel">
              <div className="panel-label">
                <span>INVESTIGATION</span>
                <span>04 <i>/ 08</i></span>
              </div>
              <h3>Live research progress</h3>
              <div className="progress-bar">
                <span />
              </div>
              <div className="progress-list">
                {steps.map(([title, desc, state], i) => (
                  <div className={`progress-item progress-${state}`} key={title}>
                    <div className="step-state">
                      {state === 'done' ? (
                        <Check size={11} />
                      ) : state === 'active' ? (
                        <span className="active-pulse" />
                      ) : (
                        <Circle size={10} />
                      )}
                    </div>
                    <div className="progress-copy">
                      <div>
                        <strong>{title}</strong>
                        <span className="step-number">{String(i + 1).padStart(2, '0')}</span>
                      </div>
                      <p>{desc}</p>
                    </div>
                  </div>
                ))}
              </div>
              <div className="source-count">
                <Database size={14} />
                <span>48 sources discovered</span>
                <ArrowUpRight size={13} />
              </div>
            </aside>
            <article className="synthesis-panel">
              <div className="synthesis-head">
                <div>
                  <span className="panel-kicker">WORKING DOCUMENT</span>
                  <h3>Research synthesis</h3>
                </div>
                <button aria-label="Document options">···</button>
              </div>
              <div className="document-meta">
                <span>RESEARCH BRIEF</span>
                <span>UPDATED JUST NOW</span>
              </div>
              <div className="document-body">
                <h4>Emerging AI Systems in Scientific Discovery</h4>
                <p className="doc-lead">
                  A review of current approaches, capabilities and open questions in AI-augmented scientific research.
                </p>
                <div className="doc-rule" />
                <h5>Research findings</h5>
                <p>
                  Recent developments in artificial intelligence have increasingly enabled scientific discovery through automated hypothesis generation, computational experimentation and cross-domain knowledge synthesis <a href="#sources" aria-label="Reference 1">[1]</a>.
                </p>
                <p>
                  However, reliability remains strongly dependent on source quality, evaluation methodology and the traceability of generated claims <a href="#sources" aria-label="Reference 2">[2]</a><a href="#sources" aria-label="Reference 3">[3]</a>.
                </p>
                <div className="key-insight">
                  <div>
                    <Sparkles size={14} /> KEY INSIGHT
                  </div>
                  <p>
                    Research acceleration is most effective when automated synthesis is paired with transparent evidence verification.
                  </p>
                </div>
                <h5>Areas for further investigation</h5>
                <p>
                  Benchmarking reproducibility across disciplines may clarify where these systems can offer the most dependable support.
                </p>
              </div>
            </article>
            <aside id="sources" className="sources-panel">
              <div className="sources-header">
                <span>REFERENCES</span>
                <span className="source-total">03</span>
              </div>
              <h3>Sources</h3>
              <p className="preview-note">Illustrative preview content</p>
              {[
                ['01', 'AI for Science: A Review', 'Research article · 2024'],
                ['02', 'Evaluating Scientific Claims', 'Methods paper · 2023'],
                ['03', 'The Future of Discovery', 'Technical report · 2024'],
              ].map(([num, title, meta]) => (
                <div className="source-item" key={num}>
                  <span className="source-num">[{num}]</span>
                  <div>
                    <strong>{title}</strong>
                    <span>{meta}</span>
                    <small>
                      <CheckCircle2 size={11} /> Citation linked
                    </small>
                  </div>
                </div>
              ))}
              <div className="source-foot">
                <ShieldCheck size={13} /> Preview citations are illustrative
              </div>
            </aside>
          </div>
          <div className="app-footer">
            <span>
              <span className="live-dot" /> SYNTHESIS UPDATED
            </span>
            <span>
              All claims link to source evidence <ArrowUpRight size={12} />
            </span>
          </div>
        </div>
        <div className="showcase-caption">
          <span>01 / INVESTIGATION VIEW</span>
          <span>A working window into the research process <ArrowDownRight size={13} /></span>
        </div>
      </section>

      <section id="features" className="features-section section-pad">
        <div className="features-header">
          <div>
            <Eyebrow>BUILT FOR THE WORK</Eyebrow>
            <h2>
              Clarity at every<br />
              <span className="serif-accent">stage of inquiry.</span>
            </h2>
          </div>
          <p>Thoughtful tools for the parts of research that demand rigor, context and care.</p>
        </div>
        <div className="features-grid">
          {features.map(({ icon: Icon, n, title, text, visual }) => (
            <article className={`feature-card feature-${visual}`} key={n}>
              <div className="feature-top">
                <span>{n}</span>
                <Icon size={17} strokeWidth={1.5} />
              </div>
              <h3>{title}</h3>
              <p>{text}</p>
              <div className="feature-visual" aria-hidden="true">
                {visual === 'pipeline' && (
                  <div className="mini-pipeline">
                    <i className="mini-done">✓</i>
                    <span />
                    <i className="mini-done">✓</i>
                    <span />
                    <i className="mini-current">↗</i>
                    <span />
                    <i className="mini-empty" />
                  </div>
                )}
                {visual === 'synthesis' && (
                  <div className="mini-text">
                    <b />
                    <i />
                    <i />
                    <i className="short" />
                    <small>[1] <b /> [2] <b /></small>
                  </div>
                )}
                {visual === 'verify' && (
                  <div className="mini-verify">
                    <span><CheckCircle2 /> CLAIM VERIFIED</span>
                    <i />
                    <i className="short" />
                    <em>↗ Source 04, p. 12</em>
                  </div>
                )}
                {visual === 'sources' && (
                  <div className="mini-sources">
                    <span><BookOpen /> Papers <b>24</b></span>
                    <span><FileText /> Reports <b>12</b></span>
                    <span><Database /> Other sources <b>12</b></span>
                  </div>
                )}
                {visual === 'workspace' && (
                  <div className="mini-workspace">
                    <span>◉ &nbsp; Investigations</span>
                    <i />
                    <i />
                    <i className="short" />
                  </div>
                )}
                {visual === 'scale' && (
                  <div className="mini-scale">
                    <span>01</span>
                    <i />
                    <span>02</span>
                    <i />
                    <span>03</span>
                    <i />
                    <span>04</span>
                  </div>
                )}
              </div>
            </article>
          ))}
        </div>
      </section>

      <section className="principles-section section-pad">
        <div className="principles-intro">
          <Eyebrow>A STANDARD OF CARE</Eyebrow>
          <h2>
            Research you can trace.<br />
            <span className="serif-accent">Insights you can inspect.</span>
          </h2>
        </div>
        <div className="principles-grid">
          {[
            ['01', 'Evidence traceability', 'Follow each insight back to its supporting material.'],
            ['02', 'Structured research', 'Move through a deliberate, visible process.'],
            ['03', 'Transparent citations', 'Keep references close to the claims they support.'],
            ['04', 'Organized investigations', 'Keep questions, sources and findings together.'],
          ].map(([n, title, text]) => (
            <article key={n}>
              <span>{n}</span>
              <div>
                <h3>{title}</h3>
                <p>{text}</p>
              </div>
              <CheckCircle2 size={16} />
            </article>
          ))}
        </div>
      </section>

      <section className="community-section evidence-section section-pad" aria-labelledby="evidence-strip-title">
        <h2 id="evidence-strip-title" className="evidence-strip-title">
          Powered by verifiable evidence.
        </h2>
        <div className="community-strip" aria-label="Research capabilities">
          <span>Multi-source research</span>
          <i aria-hidden="true" />
          <span>Evidence traceability</span>
          <i aria-hidden="true" />
          <span>Citation-backed synthesis</span>
          <i aria-hidden="true" />
          <span>Structured knowledge</span>
        </div>
      </section>

      <section id="pricing" className="pricing-section section-pad">
        <div className="section-heading">
          <Eyebrow>ACCESS, ON YOUR TERMS</Eyebrow>
          <h2>
            Choose how<br />
            you <span className="serif-accent">research.</span>
          </h2>
          <p>Start exploring and scale your research workflow when you need more.</p>
        </div>
        <div className="pricing-grid">
          <article className="price-card">
            <span className="plan-index">01 / INDIVIDUAL</span>
            <h3>Independent inquiry</h3>
            <p>For students and researchers exploring a question of their own.</p>
            <div className="price-config">Plan details <span>To be announced</span></div>
            <Link href="/login">Explore the workspace <ArrowRight size={14} /></Link>
          </article>
          <article className="price-card price-card-accent">
            <span className="plan-index">02 / TEAMS</span>
            <h3>Research together</h3>
            <p>For R&amp;D groups and academic teams working across disciplines.</p>
            <div className="price-config">Plan details <span>To be announced</span></div>
            <a href="#capabilities">Find your workflow <ArrowRight size={14} /></a>
          </article>
          <article className="price-card">
            <span className="plan-index">03 / INSTITUTIONS</span>
            <h3>At institutional scale</h3>
            <p>For universities and organizations shaping research practice.</p>
            <div className="price-config">Plan details <span>To be announced</span></div>
            <a href="#contact">Discuss institutional access <ArrowRight size={14} /></a>
          </article>
        </div>
        <p className="pricing-note">
          <span /> Pricing and plan availability are configurable and have not yet been announced.
        </p>
      </section>

      <section id="contact" className="final-cta-section section-pad">
        <div className="cta-orbit" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <Eyebrow>YOUR NEXT QUESTION STARTS HERE</Eyebrow>
        <h2>
          Investigate deeper.<br />
          <span className="serif-accent">Move forward with confidence.</span>
        </h2>
        <p>Bring your research question into AXIOM and build a clearer path from discovery to evidence.</p>
        <div className="hero-actions">
          <Link className="button-primary" href="/login">
            Explore AXIOM <ArrowRight size={16} />
          </Link>
          <a className="button-secondary" href="#workflow">
            See how it works <ChevronDown size={15} />
          </a>
        </div>
        <span className="cta-note">A research intelligence workspace, designed with rigor.</span>
      </section>

      <footer className="footer">
        <div className="footer-main">
          <div className="footer-brand-block">
            <a className="brand" href="#home">
              <Mark />
              <span className="brand-word">AXIOM</span>
            </a>
            <p>Research intelligence for questions that matter.</p>
          </div>
          <div className="footer-column">
            <span>EXPLORE</span>
            <a href="#workflow">Research workflow</a>
            <a href="#features">Capabilities</a>
            <Link href="/login">Workspace preview</Link>
          </div>
          <div className="footer-column">
            <span>FOR RESEARCH</span>
            <a href="#capabilities">Students &amp; scholars</a>
            <a href="#capabilities">R&amp;D teams</a>
            <a href="#capabilities">Institutions</a>
          </div>
          <div className="footer-column">
            <span>INFORMATION</span>
            <a href="#pricing">Access plans</a>
            <a href="#contact">Contact integration point</a>
            <a href="#home">About AXIOM</a>
          </div>
        </div>
        <div className="footer-bottom">
          <span>© 2025 AXIOM RESEARCH INTELLIGENCE</span>
          <span>BUILT FOR THE PURSUIT OF UNDERSTANDING <span className="footer-star">✳</span></span>
        </div>
      </footer>
    </main>
  )
}
