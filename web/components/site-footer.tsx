export function SiteFooter({ homeHref = '/' }: { homeHref?: string }) {
  return (
    <footer className="footer wrap">
      <a href={homeHref} className="wordmark" aria-label="VoRoute"><span className="wordmark-name">Vo<span>Route</span></span></a>
      <div className="footer-contact">
        <a className="footer-email" href="mailto:support@voroute.com">support@voroute.com</a>
        <a href="https://instagram.com/voroute" target="_blank" rel="noopener noreferrer">Instagram @voroute</a>
        <a href="https://linkedin.com/in/aymishra01" target="_blank" rel="noopener noreferrer">LinkedIn</a>
      </div>
      <span>© 2025 VoRoute. Built for better deliveries.</span>
    </footer>
  )
}
