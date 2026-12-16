'use client'

import { motion } from 'framer-motion'
import { ArrowRight, Check, FileSpreadsheet, Menu, Mic, Phone, ShieldCheck } from 'lucide-react'
import { useState } from 'react'

const steps = [
  { number: '01', title: 'Send the file', text: 'Send us a CSV of your recent COD orders — the same file you export from Shopify (order ID, name, phone, amount).', icon: FileSpreadsheet },
  { number: '02', title: 'We call them', text: 'We call them in natural Hinglish and confirm each one, before anything ships.', icon: Phone },
  { number: '03', title: 'You get the report', text: 'You get a report — which confirmed, which declined, which were unreachable. Your real RTO risk in black and white.', icon: ShieldCheck },
]

const reasons = [
  { title: 'Zero risk, real orders', text: "We're a newer, focused tool — so we prove it on your real orders first, at zero risk, before you route a single live order through us.", icon: ShieldCheck },
  { title: 'Built for Indian D2C', text: 'Hindi/Hinglish voice that tier-2/tier-3 customers actually answer — not another WhatsApp message they ignore.', icon: Mic },
  { title: 'Never a false confirm', text: 'An unclear or unanswered call is never marked confirmed. A confirmation always means a real one.', icon: Check },
]

function Mark({ size = 26 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 80 80" role="img" aria-label="VoRoute">
      <g fill="none" stroke="#38bdf8" strokeWidth="5" strokeLinecap="round">
        <line x1="12" y1="34" x2="12" y2="46" />
        <line x1="23" y1="26" x2="23" y2="54" />
        <line x1="34" y1="18" x2="34" y2="54" />
      </g>
      <path d="M40 44 l8 11 l20 -28" fill="none" stroke="#7cd4fb" strokeWidth="6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function Reveal({ children, delay = 0, className = '' }: { children: React.ReactNode; delay?: number; className?: string }) {
  return <motion.div initial={false} whileInView={{ opacity: 1, y: 0 }} viewport={{ once: true, amount: 0.15 }} transition={{ duration: 0.65, delay, ease: [0.22, 1, 0.36, 1] }} className={className}>{children}</motion.div>
}

export default function PilotPage() {
  const [menuOpen, setMenuOpen] = useState(false)
  return (
    <main className="site-shell">
      <nav className="nav wrap">
        <a href="/" className="wordmark"><Mark />Vo<span>Route</span></a>
        <div className={`nav-links ${menuOpen ? 'open' : ''}`}>
          <a href="/#how" onClick={() => setMenuOpen(false)}>How it works</a>
          <a href="/#why" onClick={() => setMenuOpen(false)}>Why VoRoute</a>
          <a href="#start" className="mobile-cta" onClick={() => setMenuOpen(false)}>Get a free pilot <ArrowRight size={15} /></a>
        </div>
        <div className="nav-actions">
          <a href="https://voroute.onrender.com/login" target="_blank" rel="noopener noreferrer" className="login">Log in</a>
          <a href="#start" className="button button-small">Get a free pilot <ArrowRight size={15} /></a>
          <button className="menu-button" aria-label="Toggle navigation" onClick={() => setMenuOpen(!menuOpen)}><Menu size={20} /></button>
        </div>
      </nav>

      <section className="hero pilot-hero wrap">
        <div className="hero-copy">
          <Reveal>
            <div className="eyebrow"><span className="eyebrow-line" /> FREE PILOT</div>
            <h1>Run a free<br /><em>VoRoute pilot.</em></h1>
            <p className="hero-sub">See exactly how many of your COD orders would have flaked — before you ship them. No integration, no commitment, no cost.</p>
            <div className="hero-actions">
              <a href="#start" className="button">Get a free pilot <ArrowRight size={17} /></a>
            </div>
          </Reveal>
        </div>
      </section>

      <section className="steps section wrap pilot-copy">
        <Reveal className="section-intro centered">
          <div className="eyebrow"><span className="eyebrow-line" /> HOW THE PILOT WORKS</div>
          <h2>Three steps. <span>No integration.</span></h2>
        </Reveal>
        <div className="step-grid cols-3">
          {steps.map((step, i) => {
            const Icon = step.icon
            return (
              <Reveal key={step.number} delay={i * 0.08}>
                <div className="step-card">
                  <div className="step-head"><span>{step.number}</span><Icon size={20} /></div>
                  <h3>{step.title}</h3>
                  <p>{step.text}</p>
                </div>
              </Reveal>
            )
          })}
        </div>
      </section>

      <section className="section wrap pilot-copy">
        <Reveal className="section-intro centered">
          <div className="eyebrow"><span className="eyebrow-line" /> WHY A PILOT</div>
          <h2>Prove it on your orders<br /><span>before anything is live.</span></h2>
        </Reveal>
        <div className="why-grid">
          {reasons.map((reason, i) => {
            const Icon = reason.icon
            return (
              <Reveal key={reason.title} delay={i * 0.08}>
                <div className="step-card">
                  <div className="step-head"><Icon size={20} /></div>
                  <h3>{reason.title}</h3>
                  <p>{reason.text}</p>
                </div>
              </Reveal>
            )
          })}
        </div>
      </section>

      <section className="section wrap">
        <Reveal className="section-intro centered">
          <div className="eyebrow"><span className="eyebrow-line" /> WHO IT&apos;S FOR</div>
          <h2>Indian D2C,<br /><span>with real COD volume.</span></h2>
          <p className="pilot-fit">Indian D2C brands with <strong>meaningful COD volume (roughly 30+ orders/day)</strong> and meaningful RTO. Under ~20 COD orders/day, we&apos;ll tell you honestly to wait.</p>
        </Reveal>
      </section>

      <section className="final-cta wrap">
        <Reveal>
          <div id="start">
          <div className="cta-glow" />
          <div className="eyebrow"><span className="eyebrow-line" /> START HERE</div>
          <h2>Send the CSV.<br /><span>We&apos;ll take it from there.</span></h2>
          <div className="pilot-contact">
            <p><span>EMAIL</span><a href="mailto:support@voroute.com">support@voroute.com</a></p>
            <p><span>INSTAGRAM</span><a href="https://instagram.com/voroute" target="_blank" rel="noopener noreferrer">@voroute</a></p>
            <p><span>LINKEDIN</span><a href="https://linkedin.com/in/aymishra01" target="_blank" rel="noopener noreferrer">linkedin.com/in/aymishra01</a></p>
            <p><span>PRIVACY</span><a href="/privacy">How a customer&apos;s name and number are used</a></p>
          </div>
          </div>
        </Reveal>
      </section>

      <footer className="footer wrap">
        <a href="/" className="wordmark"><Mark />Vo<span>Route</span></a>
        <span>© 2025 VoRoute. Built for better deliveries.</span>
        <a href="mailto:support@voroute.com">support@voroute.com</a>
      </footer>
    </main>
  )
}
