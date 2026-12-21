import { useCallback, useEffect, useMemo, useState } from "react";
import HeroSection from "./components/HeroSection";
import MapPanel from "./components/MapPanel";
import DirectoryPanel from "./components/DirectoryPanel";

const BASE = import.meta.env.BASE_URL;

function detectInitialTheme() {
  const stored = window.localStorage.getItem("os-bhugol-theme");
  if (stored === "light" || stored === "dark") return stored;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function readInitialUrlParams() {
  try {
    const params = new URLSearchParams(window.location.search);
    return {
      city: params.get("city") || null,
      era: params.get("era") || null,
      ward: params.get("ward") || null
    };
  } catch {
    return { city: null, era: null, ward: null };
  }
}

export default function App() {
  const initialParams = useMemo(() => readInitialUrlParams(), []);
  const [theme, setTheme] = useState(detectInitialTheme);
  const [manifest, setManifest] = useState(null);
  const [mapData, setMapData] = useState(null);
  const [selectedId, setSelectedId] = useState(initialParams.city);
  const [requestedEra, setRequestedEra] = useState(
    initialParams.city && initialParams.era
      ? { cityId: initialParams.city, eraKey: initialParams.era, token: 0 }
      : null
  );
  const [query, setQuery] = useState("");
  const [error, setError] = useState(null);
  const [selectedDistrict, setSelectedDistrict] = useState(null);
  const [openStates, setOpenStates] = useState({ Maharashtra: true });
  const [isMapExpanded, setIsMapExpanded] = useState(false);
  const [shareCopied, setShareCopied] = useState(false);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    window.localStorage.setItem("os-bhugol-theme", theme);
  }, [theme]);

  useEffect(() => {
    if (!isMapExpanded) return;
    const onKey = (e) => {
      if (e.key === "Escape") setIsMapExpanded(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isMapExpanded]);

  const toggleTheme = () => setTheme((prev) => (prev === "dark" ? "light" : "dark"));

  useEffect(() => {
    const run = async () => {
      try {
        const [manifestRes, mapRes] = await Promise.all([
          fetch(`${BASE}generated/municipalities-index.json`),
          fetch(`${BASE}generated/municipalities-map.geojson`)
        ]);

        if (!manifestRes.ok || !mapRes.ok) {
          throw new Error("Failed to load generated site data.");
        }

        const loadedManifest = await manifestRes.json();
        const loadedMap = await mapRes.json();
        setManifest(loadedManifest);
        setMapData(loadedMap);

        // Validate initial URL city parameter against loaded manifest
        if (initialParams.city) {
          const exists = loadedManifest.municipalities?.some((m) => m.id === initialParams.city);
          if (!exists) setSelectedId(null);
        }
      } catch (err) {
        setError(err.message);
      }
    };
    run();
  }, [initialParams.city]);

  const municipalities = manifest?.municipalities || [];

  const summaryStats = useMemo(() => {
    const totalWards = municipalities.reduce((sum, m) => sum + (m.stats?.ward_count || 0), 0);
    const statesCount = new Set(municipalities.map((m) => m.state)).size;
    const historicalLayers = municipalities.reduce(
      (sum, m) => sum + Math.max(0, (m.map?.eras?.length || 1) - 1),
      0
    );
    return {
      municipalities: municipalities.length,
      totalWards,
      statesCount,
      historicalLayers
    };
  }, [municipalities]);

  const groupedByState = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = municipalities.filter((m) =>
      [m.name, m.name_local, m.district, m.state].some((val) => val?.toLowerCase().includes(q))
    );

    const grouped = filtered.reduce((acc, m) => {
      if (!acc[m.state]) acc[m.state] = {};
      if (!acc[m.state][m.district]) acc[m.state][m.district] = [];
      acc[m.state][m.district].push(m);
      return acc;
    }, {});

    const ordered = {};
    Object.keys(grouped)
      .sort((a, b) => (a === "Maharashtra" ? -1 : b === "Maharashtra" ? 1 : a.localeCompare(b)))
      .forEach((k) => {
        ordered[k] = grouped[k];
      });
    return ordered;
  }, [municipalities, query]);

  const toggleState = (stateName) => {
    setOpenStates((prev) => ({ ...prev, [stateName]: !prev[stateName] }));
  };

  const selectMunicipality = useCallback((id) => {
    setSelectedDistrict(null);
    setSelectedId(id);
  }, []);

  const inspectOnMap = useCallback((id, eraKey = null) => {
    setSelectedDistrict(null);
    setSelectedId(id);
    if (eraKey) {
      setRequestedEra({ cityId: id, eraKey, token: Date.now() });
    }
    const mapSection = document.getElementById("map");
    mapSection?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, []);

  const selectDistrict = (stateName, distName) => {
    setSelectedId(null);
    setSelectedDistrict({ state: stateName, district: distName });
  };

  const syncUrlState = useCallback(({ city, era, ward }) => {
    try {
      const url = new URL(window.location.href);
      if (city) url.searchParams.set("city", city);
      else url.searchParams.delete("city");
      if (era) url.searchParams.set("era", era);
      else url.searchParams.delete("era");
      if (ward) url.searchParams.set("ward", ward);
      else url.searchParams.delete("ward");
      window.history.replaceState({}, "", url.pathname + url.search + url.hash);
    } catch {
      // Ignore history API errors in restricted WebViews
    }
  }, []);

  const handleCopyShareLink = async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      setShareCopied(true);
      window.setTimeout(() => setShareCopied(false), 1600);
    } catch {
      // Ignore cleanly
    }
  };

  const selectedMunicipality = municipalities.find((item) => item.id === selectedId) || null;
  const districtMunis = selectedDistrict
    ? municipalities.filter((m) => m.state === selectedDistrict.state && m.district === selectedDistrict.district)
    : [];

  return (
    <div className="app-shell">
      <header className="site-header">
        <div className="logo">OS-Bhugol</div>
        <nav>
          <a href="#map">Map</a>
          <a href="#directory">Directory</a>
          <a href="https://github.com/mahanvyakti/OS-Bhugol" target="_blank" rel="noreferrer">GitHub</a>
          <button className="btn btn-small" onClick={toggleTheme} style={{ padding: "0.4rem 0.6rem" }}>
            {theme === "dark" ? "Light" : "Dark"}
          </button>
        </nav>
      </header>

      <main className="main-content">
        {error && (
          <section className="bento-box" style={{ gridColumn: "span 12" }} role="alert">
            <div className="bento-header">Data Error</div>
            <p style={{ margin: 0 }}>{error}</p>
          </section>
        )}

        <HeroSection onQuickSelect={inspectOnMap} />

        <section className="bento-box bento-stats">
          <div className="bento-header">Quick Stats</div>
          <div className="stats-grid">
            <div className="stat-card">
              <span className="stat-val">{summaryStats.municipalities}</span>
              <span className="stat-label">Municipalities</span>
            </div>
            <div className="stat-card">
              <span className="stat-val">{summaryStats.totalWards.toLocaleString()}</span>
              <span className="stat-label">Total Wards</span>
            </div>
            <div className="stat-card">
              <span className="stat-val">{summaryStats.statesCount}</span>
              <span className="stat-label">States &amp; UTs</span>
            </div>
            <div className="stat-card">
              <span className="stat-val">{summaryStats.historicalLayers}</span>
              <span className="stat-label">Historical Eras</span>
            </div>
          </div>
        </section>

        <section id="map" className={`bento-box bento-map ${isMapExpanded ? "bento-map-expanded" : ""}`}>
          <div className="bento-header bento-header-row">
            <span>Geospatial Explorer</span>
            <div className="bento-header-actions">
              {selectedId && (
                <button
                  type="button"
                  className="btn btn-small header-mini-btn"
                  onClick={handleCopyShareLink}
                >
                  {shareCopied ? "Link Copied" : "Share"}
                </button>
              )}
              <button
                type="button"
                className="btn btn-small header-mini-btn"
                onClick={() => setIsMapExpanded((v) => !v)}
              >
                {isMapExpanded ? "Close" : "Expand"}
              </button>
              <button
                type="button"
                className="btn btn-small header-mini-btn"
                onClick={() => setSelectedId(null)}
              >
                Reset Map
              </button>
            </div>
          </div>
          <MapPanel
            mapData={mapData}
            municipalities={municipalities}
            selectedId={selectedId}
            onSelect={selectMunicipality}
            selectedMunicipality={selectedMunicipality}
            theme={theme}
            requestedEra={requestedEra}
            initialWardParam={initialParams.ward}
            onUrlStateChange={syncUrlState}
            isExpanded={isMapExpanded}
          />
        </section>

        <DirectoryPanel
          groupedByState={groupedByState}
          query={query}
          onQueryChange={setQuery}
          openStates={openStates}
          onToggleState={toggleState}
          selectedId={selectedId}
          selectedMunicipality={selectedMunicipality}
          selectedDistrict={selectedDistrict}
          districtMunis={districtMunis}
          onSelectMunicipality={selectMunicipality}
          onSelectDistrict={selectDistrict}
          onInspectOnMap={inspectOnMap}
        />

        <section className="bento-box bento-use-cases">
          <div className="bento-header">Applications</div>
          <div className="use-cases-grid">
            <div>
              <h4 style={{ marginBottom: "0.5rem" }}>Civic Tech</h4>
              <p className="muted" style={{ fontSize: "0.9rem", margin: 0 }}>
                Build dashboards, election maps, and service delivery trackers using precise ward outlines.
              </p>
            </div>
            <div>
              <h4 style={{ marginBottom: "0.5rem" }}>Urban Planning</h4>
              <p className="muted" style={{ fontSize: "0.9rem", margin: 0 }}>
                Analyze infrastructure distribution and population density across administrative zones.
              </p>
            </div>
            <div>
              <h4 style={{ marginBottom: "0.5rem" }}>Data Journalism</h4>
              <p className="muted" style={{ fontSize: "0.9rem", margin: 0 }}>
                Create interactive stories that help citizens understand their local government boundaries.
              </p>
            </div>
          </div>
        </section>

        <footer className="bento-box bento-footer">
          <div className="bento-header">Credits &amp; Info</div>
          <div className="credits-grid">
            <div className="credit-item">
              <h4>Project Author</h4>
              <p>
                OS-Bhugol is maintained by <strong>Rajan Gaul</strong>. A project dedicated to open-access geographic data for India.
              </p>
              <div className="credit-links">
                <a href="https://x.com/RajanGaul" target="_blank" rel="noreferrer" className="btn btn-small">
                  X / Twitter
                </a>
                <a href="https://rajangaul.com/" target="_blank" rel="noreferrer" className="btn btn-small">
                  Portfolio
                </a>
              </div>
            </div>
            <div className="credit-item">
              <h4>Data Sources</h4>
              <p>
                Special thanks to the <i><a href="https://opencity.in/" target="_blank" rel="noreferrer">OpenCity</a></i> community and various municipal portals for facilitating public data access.
              </p>
              <div className="credit-links">
                <a href="https://github.com/mahanvyakti/OS-Bhugol/blob/main/CONTRIBUTING.md" target="_blank" rel="noreferrer" className="btn btn-small">
                  Contribute Data
                </a>
                <a href="https://github.com/mahanvyakti/OS-Bhugol/issues" target="_blank" rel="noreferrer" className="btn btn-small">
                  Report Issues
                </a>
              </div>
            </div>
          </div>
          <div className="footer-bottom">
            <span>© {new Date().getFullYear()} OS-Bhugol Open Source Project</span>
            <span>Built with React + Leaflet</span>
          </div>
        </footer>
      </main>
    </div>
  );
}
