const FEATURED_CITIES = [
  { label: "Mumbai", id: "maharashtra-mumbai-brihanmumbai-municipal-corporation" },
  { label: "Pune", id: "maharashtra-pune-pune-municipal-corporation" },
  { label: "Delhi", id: "delhi-new-delhi-municipal-corporation-of-delhi" },
  { label: "Bengaluru", id: "karnataka-bengaluru-urban-bruhat-bengaluru-mahanagara-palike" },
  { label: "Parbhani", id: "maharashtra-parbhani-parbhani-municipal-corporation" },
  { label: "Vadodara", id: "gujarat-vadodara-vadodara-municipal-corporation" }
];

export default function HeroSection({ onQuickSelect }) {
  return (
    <section className="bento-box bento-hero" aria-labelledby="hero-title">
      <div className="bento-header">Context</div>
      <h1 id="hero-title">Open civic boundaries for builders.</h1>
      <p>
        Machine-readable municipal and ward-level geographic data,
        versioned and ready for your next civic-tech project.
      </p>
      <div className="hero-actions" style={{ justifyContent: "flex-start", marginTop: "1.5rem" }}>
        <a className="btn btn-primary" href="#map">Explore Map</a>
        <a className="btn" href="https://github.com/mahanvyakti/OS-Bhugol" target="_blank" rel="noreferrer">GitHub Repo</a>
      </div>
      {onQuickSelect && (
        <div className="hero-quick-jump" aria-label="Quick jump to major cities">
          <span className="stat-label">Quick jump:</span>
          <div className="hero-quick-links">
            {FEATURED_CITIES.map((city) => (
              <button
                key={city.id}
                type="button"
                className="quick-jump-btn"
                onClick={() => onQuickSelect(city.id)}
              >
                {city.label}
              </button>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
