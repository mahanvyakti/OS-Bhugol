import { useMemo, useState } from "react";
import { rawGithubUrl, treeGithubUrl } from "../utils/geo";

function formatTypeLabel(type) {
  if (!type) return "Municipality";
  return type
    .split("_")
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ");
}

export default function DirectoryPanel({
  groupedByState,
  query,
  onQueryChange,
  openStates,
  onToggleState,
  selectedId,
  selectedMunicipality,
  selectedDistrict,
  districtMunis,
  onSelectMunicipality,
  onSelectDistrict,
  onInspectOnMap
}) {
  const [snippetTab, setSnippetTab] = useState("curl");
  const [copiedKey, setCopiedKey] = useState(null);

  const copyText = async (key, text) => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey((prev) => (prev === key ? null : prev)), 1600);
    } catch {
      // Clipboard API unavailable in non-secure contexts; ignore cleanly
    }
  };

  const fileDownloads = useMemo(() => {
    if (!selectedMunicipality) return null;
    const wardsList = selectedMunicipality.paths?.wards || [];
    const primaryGeojson =
      wardsList.find((p) => p.endsWith("/wards/wards.geojson")) ||
      wardsList.find((p) => p.endsWith(".geojson"));
    const primaryKml =
      wardsList.find((p) => p.endsWith("/wards/wards.kml")) ||
      wardsList.find((p) => p.endsWith(".kml"));
    const boundaryGeojson = selectedMunicipality.paths?.boundary;
    const metaJson = selectedMunicipality.paths?.meta;

    return {
      wardsGeojsonUrl: rawGithubUrl(primaryGeojson) || selectedMunicipality.links?.geometry_raw,
      wardsKmlUrl: rawGithubUrl(primaryKml),
      boundaryUrl: rawGithubUrl(boundaryGeojson),
      metaUrl: rawGithubUrl(metaJson) || selectedMunicipality.links?.meta,
      folderUrl: treeGithubUrl(selectedMunicipality.paths?.root) || selectedMunicipality.links?.folder
    };
  }, [selectedMunicipality]);

  const codeSnippets = useMemo(() => {
    const url = fileDownloads?.wardsGeojsonUrl || "";
    return {
      curl: `curl -L "${url}" -o wards.geojson`,
      js: `const res = await fetch("${url}");\nconst geojson = await res.json();\nconsole.log(geojson.features.length, "wards");`,
      python: `import geopandas as gpd\ngdf = gpd.read_file("${url}")\nprint(gdf[["ward_number", "ward_name_en", "area_sq_km"]].head())`
    };
  }, [fileDownloads]);

  const eras = selectedMunicipality?.map?.eras || [];
  const showLocalName =
    selectedMunicipality?.name_local &&
    selectedMunicipality.name_local.trim().toLowerCase() !==
      selectedMunicipality.name?.trim().toLowerCase();

  return (
    <section id="directory" className="bento-box bento-directory">
      <div className="bento-header">Database Directory</div>
      <div className="directory-split">
        <div className="directory-list-side">
          <input
            type="search"
            value={query}
            placeholder="Search municipality, district, state..."
            className="directory-search"
            aria-label="Search municipality database"
            onChange={(e) => onQueryChange(e.target.value)}
          />
          <div className="directory-tree">
            {Object.entries(groupedByState).map(([state, districts]) => {
              const stateTotal = Object.values(districts).reduce((s, list) => s + list.length, 0);
              const isOpen = Boolean(query.trim()) || Boolean(openStates[state]);
              return (
                <div key={state} className="state-group">
                  <button
                    type="button"
                    className="state-header-btn"
                    aria-expanded={isOpen}
                    onClick={() => onToggleState(state)}
                  >
                    <span className="state-header-name">{state}</span>
                    <span className="state-header-count">
                      {stateTotal} {isOpen ? "−" : "+"}
                    </span>
                  </button>
                  {isOpen && (
                    <div className="district-list">
                      {Object.entries(districts).map(([district, munis]) => (
                        <div key={district} className="district-block">
                          <button
                            type="button"
                            className={`district-btn ${selectedDistrict?.district === district ? "active" : ""}`}
                            onClick={() => onSelectDistrict(state, district)}
                          >
                            {district} (District)
                          </button>
                          <div className="district-munis">
                            {munis.map((m) => (
                              <button
                                key={m.id}
                                type="button"
                                className={`municipality-chip ${selectedId === m.id ? "selected" : ""}`}
                                onClick={() => onSelectMunicipality(m.id)}
                              >
                                <span className="municipality-chip-name">{m.name}</span>
                                <span className="sidebar-item-meta">{m.stats?.ward_count || "?"}w</span>
                              </button>
                            ))}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
            {Object.keys(groupedByState).length === 0 && (
              <p className="muted" style={{ fontSize: "0.85rem", margin: "0.5rem 0" }}>
                No matching municipalities found.
              </p>
            )}
          </div>
        </div>

        <div className="directory-detail-side">
          {selectedMunicipality ? (
            <div className="detail-content">
              <div className="detail-title-group">
                <span className="stat-label">{formatTypeLabel(selectedMunicipality.type)}</span>
                <div className="detail-heading-row">
                  <h2 className="detail-title">{selectedMunicipality.name}</h2>
                  {showLocalName && (
                    <span className="detail-local-name">{selectedMunicipality.name_local}</span>
                  )}
                </div>
              </div>

              <div className="detail-kpi-row">
                <div className="detail-kpi">
                  <div className="stat-label">District</div>
                  <div className="detail-kpi-val">{selectedMunicipality.district}</div>
                </div>
                <div className="detail-kpi">
                  <div className="stat-label">State</div>
                  <div className="detail-kpi-val">{selectedMunicipality.state}</div>
                </div>
                <div className="detail-kpi">
                  <div className="stat-label">Wards</div>
                  <div className="detail-kpi-val">{selectedMunicipality.stats?.ward_count || "N/A"}</div>
                </div>
                {eras.length > 1 && (
                  <div className="detail-kpi">
                    <div className="stat-label">Eras</div>
                    <div className="detail-kpi-val">{eras.length}</div>
                  </div>
                )}
              </div>

              <div className="detail-actions">
                <button
                  type="button"
                  className="btn btn-primary btn-small"
                  onClick={() => onInspectOnMap(selectedMunicipality.id)}
                >
                  Inspect on Map
                </button>
                {fileDownloads?.wardsGeojsonUrl && (
                  <a href={fileDownloads.wardsGeojsonUrl} download className="btn btn-small">
                    Wards GeoJSON
                  </a>
                )}
                {fileDownloads?.wardsKmlUrl && (
                  <a href={fileDownloads.wardsKmlUrl} download className="btn btn-small">
                    Wards KML
                  </a>
                )}
                {fileDownloads?.boundaryUrl && (
                  <a href={fileDownloads.boundaryUrl} download className="btn btn-small">
                    Boundary GeoJSON
                  </a>
                )}
                {fileDownloads?.folderUrl && (
                  <a href={fileDownloads.folderUrl} target="_blank" rel="noreferrer" className="btn btn-small">
                    Browse Repo
                  </a>
                )}
              </div>

              <div className="meta-card">
                <div className="stat-label" style={{ marginBottom: "0.75rem" }}>
                  Technical Metadata
                </div>
                <div className="meta-grid">
                  <div className="meta-cell">
                    <span className="meta-key">Geometry Source</span>
                    <code className="meta-code meta-code-accent">
                      {selectedMunicipality.map?.geometry_source || "Unknown"}
                    </code>
                  </div>
                  <div className="meta-cell">
                    <span className="meta-key">Coordinate System</span>
                    <span className="meta-val">WGS84 (EPSG:4326)</span>
                  </div>
                  <div className="meta-cell">
                    <span className="meta-key">Centroid</span>
                    <div className="meta-inline-copy">
                      <code className="meta-code">
                        {selectedMunicipality.map?.centroid?.lat}, {selectedMunicipality.map?.centroid?.lng}
                      </code>
                      <button
                        type="button"
                        className="inline-copy-btn"
                        onClick={() =>
                          copyText(
                            "centroid",
                            `${selectedMunicipality.map?.centroid?.lat}, ${selectedMunicipality.map?.centroid?.lng}`
                          )
                        }
                      >
                        {copiedKey === "centroid" ? "Copied" : "Copy"}
                      </button>
                    </div>
                  </div>
                  <div className="meta-cell">
                    <span className="meta-key">Formats</span>
                    <span className="meta-val">
                      {selectedMunicipality.stats?.formats_available?.join(", ") || "GeoJSON"}
                    </span>
                  </div>
                  <div className="meta-cell">
                    <span className="meta-key">Last Updated</span>
                    <span className="meta-val">{selectedMunicipality.last_updated || "N/A"}</span>
                  </div>
                  <div className="meta-cell meta-cell-wide">
                    <span className="meta-key">Repository Path</span>
                    <div className="meta-inline-copy">
                      <code className="meta-code">{selectedMunicipality.paths?.root}</code>
                      <button
                        type="button"
                        className="inline-copy-btn"
                        onClick={() => copyText("path", selectedMunicipality.paths?.root)}
                      >
                        {copiedKey === "path" ? "Copied" : "Copy"}
                      </button>
                    </div>
                  </div>
                </div>
              </div>

              {eras.length > 1 && (
                <div className="meta-card">
                  <div className="stat-label" style={{ marginBottom: "0.65rem" }}>
                    Versioned / Historical Eras ({eras.length})
                  </div>
                  <div className="era-list">
                    {eras.map((era) => (
                      <div key={era.key} className="era-row">
                        <div className="era-row-info">
                          <strong>{era.label}</strong>
                          <span className="sidebar-item-meta">{era.wards} wards</span>
                        </div>
                        <div className="era-row-actions">
                          <button
                            type="button"
                            className="inline-copy-btn"
                            onClick={() => onInspectOnMap(selectedMunicipality.id, era.key)}
                          >
                            View
                          </button>
                          {era.raw_url && (
                            <a href={era.raw_url} download className="inline-copy-btn">
                              GeoJSON
                            </a>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="snippet-card">
                <div className="snippet-header">
                  <div className="map-mode-group" role="tablist" aria-label="Code snippet language">
                    {[
                      ["curl", "cURL"],
                      ["js", "Fetch JS"],
                      ["python", "GeoPandas"]
                    ].map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        role="tab"
                        aria-selected={snippetTab === key}
                        className={`map-mode-btn ${snippetTab === key ? "active" : ""}`}
                        onClick={() => setSnippetTab(key)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                  <button
                    type="button"
                    className="inline-copy-btn"
                    onClick={() => copyText("snippet", codeSnippets[snippetTab])}
                  >
                    {copiedKey === "snippet" ? "Copied" : "Copy snippet"}
                  </button>
                </div>
                <pre className="snippet-pre">
                  <code>{codeSnippets[snippetTab]}</code>
                </pre>
              </div>
            </div>
          ) : selectedDistrict ? (
            <div className="detail-content">
              <div className="stat-label">District Summary</div>
              <h2 className="detail-title" style={{ marginTop: "0.35rem" }}>
                {selectedDistrict.district}
              </h2>
              <p className="muted" style={{ margin: "0.25rem 0 1.25rem" }}>
                {selectedDistrict.state}, India
              </p>

              <div className="district-summary-kpis">
                <div className="stat-card">
                  <span className="stat-val">{districtMunis.length}</span>
                  <span className="stat-label">Municipalities Indexed</span>
                </div>
                <div className="stat-card">
                  <span className="stat-val">
                    {districtMunis.reduce((sum, m) => sum + (m.stats?.ward_count || 0), 0).toLocaleString()}
                  </span>
                  <span className="stat-label">Total Wards</span>
                </div>
              </div>

              <div className="stat-label" style={{ marginBottom: "0.75rem" }}>
                Municipalities in {selectedDistrict.district}
              </div>
              <div className="district-munis">
                {districtMunis.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    className="municipality-chip"
                    onClick={() => onSelectMunicipality(m.id)}
                  >
                    <span className="municipality-chip-name">{m.name}</span>
                    <span className="sidebar-item-meta">{m.stats?.ward_count || "N/A"}w</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="detail-empty">
              <svg
                width="36"
                height="36"
                viewBox="0 0 36 36"
                fill="none"
                aria-hidden="true"
                style={{ marginBottom: "0.85rem", opacity: 0.45 }}
              >
                <rect x="4" y="4" width="28" height="28" rx="3" stroke="currentColor" strokeWidth="1.5" />
                <line x1="18" y1="4" x2="18" y2="32" stroke="currentColor" strokeWidth="1.2" />
                <line x1="4" y1="18" x2="32" y2="18" stroke="currentColor" strokeWidth="1.2" />
                <circle cx="18" cy="18" r="4" stroke="currentColor" strokeWidth="1.5" />
              </svg>
              <h3>Select a municipality or district</h3>
              <p className="muted" style={{ maxWidth: "34ch", fontSize: "0.9rem", margin: "0.5rem 0 0" }}>
                Choose any entry from the directory to inspect metadata, download GeoJSON or KML, or copy ready-to-run code snippets.
              </p>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
