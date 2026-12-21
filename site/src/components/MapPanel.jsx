import { useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import {
  computeFeatureCenter,
  findFeatureContainingPoint,
  findNearestMunicipality,
  getWardInfo,
  parseLatLng,
  rawGithubUrl,
  treeGithubUrl
} from "../utils/geo";

function getBasemapConfigs() {
  const isLocal =
    typeof window !== "undefined" &&
    (window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1");
  const base = import.meta.env.BASE_URL || "/OS-Bhugol/";

  if (isLocal) {
    return {
      minimal_dark: {
        url: `${base}__tiles/gray-dark/{z}/{y}/{x}`,
        refUrl: `${base}__tiles/gray-dark-ref/{z}/{y}/{x}`,
        attribution: "Tiles &copy; Esri Dark Gray Canvas",
        maxZoom: 16
      },
      minimal_light: {
        url: `${base}__tiles/gray-light/{z}/{y}/{x}`,
        refUrl: `${base}__tiles/gray-light-ref/{z}/{y}/{x}`,
        attribution: "Tiles &copy; Esri Light Gray Canvas",
        maxZoom: 16
      },
      osm: {
        url: `${base}__tiles/osm/{z}/{x}/{y}.png`,
        attribution: "&copy; OpenStreetMap contributors",
        maxZoom: 19
      },
      satellite: {
        url: `${base}__tiles/sat/{z}/{y}/{x}`,
        attribution: "Tiles &copy; Esri World Imagery",
        maxZoom: 18
      }
    };
  }

  return {
    minimal_dark: {
      url: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
      refUrl: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}",
      attribution: "Tiles &copy; Esri Dark Gray Canvas",
      maxZoom: 16
    },
    minimal_light: {
      url: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}",
      refUrl: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Reference/MapServer/tile/{z}/{y}/{x}",
      attribution: "Tiles &copy; Esri Light Gray Canvas",
      maxZoom: 16
    },
    osm: {
      url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 19
    },
    satellite: {
      url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      attribution: "Tiles &copy; Esri World Imagery",
      maxZoom: 18
    }
  };
}

export default function MapPanel({
  mapData,
  municipalities,
  selectedId,
  onSelect,
  selectedMunicipality,
  theme,
  requestedEra,
  initialWardParam,
  onUrlStateChange,
  isExpanded
}) {
  const [sidebarTab, setSidebarTab] = useState("cities"); // cities | wards
  const [sidebarQuery, setSidebarQuery] = useState("");
  const [wardQuery, setWardQuery] = useState("");
  const [wardSort, setWardSort] = useState("number"); // number | area_desc | area_asc
  const [filterMode, setFilterMode] = useState("all"); // all | corp | mh | multi_era
  const [visibleLimit, setVisibleLimit] = useState(60);
  const [basemap, setBasemap] = useState("minimal"); // minimal | osm | satellite
  const [showLabels, setShowLabels] = useState(false);
  const [eraByCity, setEraByCity] = useState({});
  const [retryToken, setRetryToken] = useState(0);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState(null);
  const [loadedWards, setLoadedWards] = useState([]);
  const [activeWard, setActiveWard] = useState(null);
  const [locateNotice, setLocateNotice] = useState(null);
  const [locating, setLocating] = useState(false);

  const activeEraKey = (selectedId && eraByCity[selectedId]) || "current";
  const setActiveEraKey = (eraKey) => {
    if (!selectedId) return;
    setEraByCity((prev) => ({ ...prev, [selectedId]: eraKey }));
  };

  const searchInputRef = useRef(null);
  const mapHostRef = useRef(null);
  const mapRef = useRef(null);
  const tileGroupRef = useRef(null);
  const geoLayerRef = useRef(null);
  const detailLayerRef = useRef(null);
  const labelLayerRef = useRef(null);
  const pinLayerRef = useRef(null);
  const detailCacheRef = useRef(new Map());
  const layerByIdRef = useRef(new Map());
  const wardLayerByKeyRef = useRef(new Map());
  const allBoundsRef = useRef(null);
  const pendingPointRef = useRef(null);
  const initialWardAppliedRef = useRef(false);

  const selectedIdRef = useRef(selectedId);
  selectedIdRef.current = selectedId;
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const selectedMuniRef = useRef(selectedMunicipality);
  selectedMuniRef.current = selectedMunicipality;
  const activeWardKeyRef = useRef(activeWard?.key || null);
  activeWardKeyRef.current = activeWard?.key || null;

  const basemapConfigs = useMemo(() => getBasemapConfigs(), []);

  // Apply external era switch requests from the Directory panel
  useEffect(() => {
    if (requestedEra?.cityId && requestedEra?.eraKey) {
      setEraByCity((prev) => ({ ...prev, [requestedEra.cityId]: requestedEra.eraKey }));
    }
  }, [requestedEra]);

  // Press "/" anywhere outside an input to focus the Explorer search
  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
      const tag = document.activeElement?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      e.preventDefault();
      searchInputRef.current?.focus();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  // Invalidate Leaflet canvas size whenever fullscreen expands/collapses
  useEffect(() => {
    if (!mapRef.current) return;
    const t = window.setTimeout(() => mapRef.current?.invalidateSize(), 60);
    return () => window.clearTimeout(t);
  }, [isExpanded]);

  // Sync URL query params cleanly via parent callback
  useEffect(() => {
    onUrlStateChange?.({
      city: selectedId || null,
      era: selectedId && activeEraKey !== "current" ? activeEraKey : null,
      ward: activeWard?.shortLabel || null
    });
  }, [selectedId, activeEraKey, activeWard, onUrlStateChange]);

  useEffect(() => {
    setActiveWard(null);
    setDetailError(null);
    setWardQuery("");
    if (!selectedId) {
      setSidebarTab("cities");
      setLoadedWards([]);
      setLocateNotice(null);
      if (pinLayerRef.current && mapRef.current) {
        mapRef.current.removeLayer(pinLayerRef.current);
        pinLayerRef.current = null;
      }
    }
  }, [selectedId]);

  const parsedCoords = useMemo(() => parseLatLng(sidebarQuery), [sidebarQuery]);

  const filteredSidebar = useMemo(() => {
    const q = sidebarQuery.trim().toLowerCase();
    return municipalities.filter((m) => {
      if (filterMode === "corp" && m.type !== "municipal_corporation") return false;
      if (filterMode === "mh" && m.state !== "Maharashtra") return false;
      if (filterMode === "multi_era" && (m.map?.eras?.length || 0) <= 1) return false;
      if (!q || parsedCoords) return true;
      return (
        m.name?.toLowerCase().includes(q) ||
        m.name_local?.toLowerCase().includes(q) ||
        m.district?.toLowerCase().includes(q) ||
        m.state?.toLowerCase().includes(q)
      );
    });
  }, [municipalities, sidebarQuery, filterMode, parsedCoords]);

  const filteredWards = useMemo(() => {
    const q = wardQuery.trim().toLowerCase();
    const list = loadedWards.filter((w) => {
      if (!q) return true;
      return (
        w.title.toLowerCase().includes(q) ||
        w.local.toLowerCase().includes(q) ||
        w.shortLabel.toLowerCase().includes(q)
      );
    });
    const sorted = [...list];
    if (wardSort === "area_desc") {
      sorted.sort((a, b) => (b.area || 0) - (a.area || 0));
    } else if (wardSort === "area_asc") {
      sorted.sort((a, b) => (a.area ?? Infinity) - (b.area ?? Infinity));
    } else {
      sorted.sort((a, b) => a.numericOrder - b.numericOrder);
    }
    return sorted;
  }, [loadedWards, wardQuery, wardSort]);

  useEffect(() => {
    setVisibleLimit(60);
  }, [sidebarQuery, filterMode]);

  const getWardStyle = useMemo(() => {
    const isDarkSurface = basemap === "satellite" || (basemap === "minimal" && theme === "dark");
    return (isSelectedWard) => {
      if (isSelectedWard) {
        return {
          color: isDarkSurface ? "#74c0fc" : "#1971c2",
          weight: 2.8,
          fillColor: isDarkSurface ? "#4dabf7" : "#228be6",
          fillOpacity: 0.42
        };
      }
      return {
        color: isDarkSurface ? "#f8f9fa" : "#1a1a1a",
        weight: 1.5,
        fillColor: isDarkSurface ? "#4dabf7" : "#228be6",
        fillOpacity: 0.18
      };
    };
  }, [basemap, theme]);

  const applyWardStyles = (selectedWardKey) => {
    wardLayerByKeyRef.current.forEach((fl, key) => {
      const active = key === selectedWardKey;
      fl.setStyle(getWardStyle(active));
      if (active) fl.bringToFront();
    });
  };

  // Update ward polygon highlighting whenever activeWard or basemap/theme changes
  useEffect(() => {
    applyWardStyles(activeWard?.key || null);
  }, [activeWard, getWardStyle]);

  const focusWard = (wardInfo, shouldZoom = true) => {
    setActiveWard(wardInfo);
    const fl = wardLayerByKeyRef.current.get(wardInfo.key);
    if (fl && mapRef.current) {
      fl.bringToFront();
      if (shouldZoom) {
        const b = fl.getBounds?.();
        if (b?.isValid()) {
          mapRef.current.fitBounds(b, { padding: [44, 44], maxZoom: 16 });
        }
      }
    }
  };

  const placePin = (lat, lng) => {
    const map = mapRef.current;
    if (!map) return;
    if (pinLayerRef.current) {
      map.removeLayer(pinLayerRef.current);
    }
    const pinIcon = L.divIcon({
      className: "map-locate-pin",
      html: `<span class="map-locate-dot"></span>`,
      iconSize: [14, 14],
      iconAnchor: [7, 7]
    });
    pinLayerRef.current = L.marker([lat, lng], { icon: pinIcon, interactive: false }).addTo(map);
  };

  const lookupCoordinates = (lat, lng) => {
    setLocateNotice(null);
    placePin(lat, lng);

    const cityHit = findFeatureContainingPoint(mapData, lat, lng);
    if (cityHit?.feature?.properties?.id) {
      const cityId = cityHit.feature.properties.id;
      const cityName = cityHit.feature.properties.name || cityId;
      pendingPointRef.current = { lat, lng, cityId };

      if (selectedIdRef.current === cityId && detailLayerRef.current) {
        // City wards already loaded: check ward immediately
        const cached = detailCacheRef.current.get(`${cityId}::${activeEraKey}`);
        if (cached) {
          const wardHit = findFeatureContainingPoint(cached, lat, lng);
          if (wardHit) {
            const info = getWardInfo(wardHit.feature.properties, wardHit.index);
            focusWard(info, true);
            setLocateNotice({
              type: "found",
              text: `Point (${lat.toFixed(4)}, ${lng.toFixed(4)}) is in ${info.title}, ${cityName}`
            });
            pendingPointRef.current = null;
            return;
          }
        }
      }
      onSelectRef.current(cityId);
      setLocateNotice({
        type: "found",
        text: `Located inside ${cityName} — resolving ward...`
      });
      return;
    }

    const nearest = findNearestMunicipality(municipalities, lat, lng);
    if (nearest && mapRef.current) {
      mapRef.current.setView([lat, lng], 10);
      setLocateNotice({
        type: "outside",
        text: `Outside indexed boundaries · nearest: ${nearest.municipality.name} (${nearest.distanceKm.toFixed(1)} km)`,
        nearestId: nearest.municipality.id,
        nearestName: nearest.municipality.name
      });
    } else {
      setLocateNotice({
        type: "outside",
        text: `Point (${lat.toFixed(4)}, ${lng.toFixed(4)}) is outside indexed boundaries`
      });
    }
  };

  const handleLocateMe = () => {
    if (!navigator.geolocation) {
      setLocateNotice({ type: "outside", text: "Geolocation is not supported in this browser." });
      return;
    }
    setLocating(true);
    setLocateNotice({ type: "info", text: "Detecting your coordinates..." });
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLocating(false);
        lookupCoordinates(pos.coords.latitude, pos.coords.longitude);
      },
      () => {
        setLocating(false);
        setLocateNotice({
          type: "outside",
          text: "Location permission denied. Tip: paste any lat, lng in the search box."
        });
      },
      { enableHighAccuracy: true, timeout: 8000 }
    );
  };

  // 1. Initialize Leaflet map once
  useEffect(() => {
    if (!mapHostRef.current || mapRef.current) return;

    const map = L.map(mapHostRef.current, {
      preferCanvas: true,
      zoomControl: true,
      minZoom: 4,
      maxZoom: 18
    }).setView([20.5937, 78.9629], 5);

    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
      tileGroupRef.current = null;
    };
  }, []);

  // 2. Swap basemap layer cleanly without changing camera position
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    if (tileGroupRef.current) {
      map.removeLayer(tileGroupRef.current);
      tileGroupRef.current = null;
    }

    const key =
      basemap === "minimal"
        ? theme === "dark"
          ? "minimal_dark"
          : "minimal_light"
        : basemap;
    const cfg = basemapConfigs[key] || basemapConfigs.minimal_light;

    const layers = [
      L.tileLayer(cfg.url, {
        attribution: cfg.attribution,
        maxZoom: cfg.maxZoom || 18
      })
    ];
    if (cfg.refUrl) {
      layers.push(
        L.tileLayer(cfg.refUrl, {
          maxZoom: cfg.maxZoom || 16,
          opacity: 0.85,
          pane: "overlayPane"
        })
      );
    }

    const group = L.layerGroup(layers).addTo(map);
    layers[0].bringToBack();
    tileGroupRef.current = group;
  }, [basemap, theme, basemapConfigs]);

  const overviewStyleFn = useMemo(() => {
    const isDarkSurface = basemap === "satellite" || (basemap === "minimal" && theme === "dark");
    return (feature) => {
      const isSelected = feature.properties?.id === selectedId;
      if (isSelected) {
        return {
          color: isDarkSurface ? "#74c0fc" : "#1971c2",
          weight: 2,
          fillOpacity: 0,
          opacity: 0.35
        };
      }
      return {
        color: isDarkSurface ? "#4dabf7" : "#1971c2",
        weight: 1.5,
        fillColor: isDarkSurface ? "#4dabf7" : "#228be6",
        fillOpacity: isDarkSurface ? 0.18 : 0.14
      };
    };
  }, [selectedId, theme, basemap]);

  // 3. Build overview municipality polygons once per mapData
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapData) return;

    if (geoLayerRef.current) {
      geoLayerRef.current.remove();
      layerByIdRef.current.clear();
      allBoundsRef.current = null;
    }

    const layer = L.geoJSON(mapData, {
      style: overviewStyleFn,
      onEachFeature: (feature, fl) => {
        const id = feature.properties?.id;
        if (id) layerByIdRef.current.set(id, fl);

        fl.bindTooltip(`${feature.properties?.name || "Municipality"} — click for wards`);
        fl.on("tooltipopen", () => {
          if (selectedIdRef.current === id) {
            fl.closeTooltip();
          }
        });
        fl.on("click", () => {
          if (!id) return;
          if (selectedIdRef.current === id) {
            if (!detailLayerRef.current) {
              setRetryToken((n) => n + 1);
            }
            return;
          }
          onSelectRef.current(id);
        });
        fl.on("mouseover", () => {
          if (selectedIdRef.current !== id) {
            fl.setStyle({ weight: 3, fillOpacity: 0.32 });
          }
        });
        fl.on("mouseout", () => {
          if (selectedIdRef.current !== id) {
            layer.resetStyle(fl);
          }
        });
      }
    }).addTo(map);

    geoLayerRef.current = layer;
    allBoundsRef.current = layer.getBounds();
    if (allBoundsRef.current?.isValid() && !selectedIdRef.current) {
      map.fitBounds(allBoundsRef.current, { padding: [20, 20] });
    }
  }, [mapData]);

  // 4. Update overview styles cleanly without resetting zoom/pan
  useEffect(() => {
    if (geoLayerRef.current) {
      geoLayerRef.current.setStyle(overviewStyleFn);
    }
  }, [overviewStyleFn]);

  // 5. Render optional minimal ward number labels cleanly
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    if (labelLayerRef.current) {
      map.removeLayer(labelLayerRef.current);
      labelLayerRef.current = null;
    }

    if (!showLabels || !selectedId || loadedWards.length === 0) return;

    const markers = [];
    for (const w of loadedWards) {
      if (!w.center) continue;
      const icon = L.divIcon({
        className: "ward-num-label",
        html: `<span>${w.shortLabel}</span>`,
        iconSize: [24, 14],
        iconAnchor: [12, 7]
      });
      markers.push(L.marker(w.center, { icon, interactive: false }));
    }
    labelLayerRef.current = L.layerGroup(markers).addTo(map);
  }, [showLabels, loadedWards, selectedId]);

  // 6. Lazy-load full-precision individual wards ONLY when selectedId or activeEraKey changes
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !geoLayerRef.current) return;

    if (detailLayerRef.current) {
      detailLayerRef.current.remove();
      detailLayerRef.current = null;
    }
    if (labelLayerRef.current) {
      map.removeLayer(labelLayerRef.current);
      labelLayerRef.current = null;
    }
    wardLayerByKeyRef.current.clear();
    setLoadedWards([]);
    setActiveWard(null);

    if (!selectedId) {
      setDetailLoading(false);
      if (allBoundsRef.current?.isValid()) {
        map.fitBounds(allBoundsRef.current, { padding: [20, 20] });
      }
      return;
    }

    const selectedLayer = layerByIdRef.current.get(selectedId);
    if (selectedLayer && activeEraKey === "current") {
      map.fitBounds(selectedLayer.getBounds(), { padding: [24, 24], maxZoom: 14 });
    }

    const muni = selectedMuniRef.current;
    const eras = muni?.map?.eras || [];
    const eraObj = eras.find((e) => e.key === activeEraKey);
    const detailRel = eraObj?.path || muni?.map?.detail_path || `generated/ulbs/${selectedId}.geojson`;
    const cacheKey = `${selectedId}::${activeEraKey}`;
    const detailUrl = `${import.meta.env.BASE_URL}${detailRel}`;
    let cancelled = false;

    async function loadDetail() {
      setDetailLoading(true);
      setDetailError(null);
      try {
        let detailGeo = detailCacheRef.current.get(cacheKey);
        if (!detailGeo) {
          let lastErr = null;
          for (let attempt = 0; attempt < 2; attempt++) {
            try {
              const resp = await fetch(detailUrl);
              if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
              detailGeo = await resp.json();
              detailCacheRef.current.set(cacheKey, detailGeo);
              lastErr = null;
              break;
            } catch (e) {
              lastErr = e;
              if (attempt === 0) {
                await new Promise((r) => setTimeout(r, 300));
              }
            }
          }
          if (lastErr || !detailGeo) throw lastErr || new Error("Failed to load wards");
        }
        if (cancelled || !mapRef.current) return;

        const wardsList = [];
        let featIdx = 0;

        const wardLayer = L.geoJSON(detailGeo, {
          style: () => getWardStyle(false),
          onEachFeature: (feat, fl) => {
            const idx = featIdx++;
            const info = {
              ...getWardInfo(feat.properties, idx),
              center: computeFeatureCenter(feat)
            };
            wardsList.push(info);
            wardLayerByKeyRef.current.set(info.key, fl);

            const mr = info.local ? ` (${info.local})` : "";
            fl.bindTooltip(`${info.title}${mr}`, { sticky: true });
            fl.on("click", (ev) => {
              L.DomEvent.stopPropagation(ev);
              setActiveWard(info);
            });
            fl.on("mouseover", () => {
              if (activeWardKeyRef.current !== info.key) {
                fl.setStyle({ weight: 2.5, fillOpacity: 0.34 });
              }
            });
            fl.on("mouseout", () => {
              fl.setStyle(getWardStyle(activeWardKeyRef.current === info.key));
            });
          }
        }).addTo(mapRef.current);

        wardLayer.bringToFront();
        detailLayerRef.current = wardLayer;
        setLoadedWards(wardsList);

        // Check if we had a pending GPS / lat-lng point lookup for this city
        const pending = pendingPointRef.current;
        if (pending && pending.cityId === selectedId) {
          pendingPointRef.current = null;
          const wardHit = findFeatureContainingPoint(detailGeo, pending.lat, pending.lng);
          if (wardHit && wardsList[wardHit.index]) {
            const matched = wardsList[wardHit.index];
            focusWard(matched, true);
            setLocateNotice({
              type: "found",
              text: `Point (${pending.lat.toFixed(4)}, ${pending.lng.toFixed(4)}) is in ${matched.title}, ${muni?.name || ""}`
            });
            return;
          }
        }

        // Check if URL deep-link specified an initial ward
        if (initialWardParam && !initialWardAppliedRef.current) {
          initialWardAppliedRef.current = true;
          const match = wardsList.find(
            (w) =>
              w.shortLabel.toLowerCase() === initialWardParam.toLowerCase() ||
              w.title.toLowerCase() === initialWardParam.toLowerCase()
          );
          if (match) {
            focusWard(match, true);
            return;
          }
        }

        const b = wardLayer.getBounds();
        if (b.isValid()) {
          mapRef.current.fitBounds(b, { padding: [24, 24], maxZoom: 15 });
        }
      } catch (err) {
        if (!cancelled) {
          setDetailError(err?.message || "Could not load wards");
        }
      } finally {
        if (!cancelled) setDetailLoading(false);
      }
    }

    loadDetail();
    return () => {
      cancelled = true;
    };
  }, [selectedId, activeEraKey, retryToken, mapData]);

  const eras = selectedMunicipality?.map?.eras || [];
  const activeEraObj = eras.find((e) => e.key === activeEraKey);
  const primaryWardsPath =
    selectedMunicipality?.paths?.wards?.find((p) => p.endsWith("/wards/wards.geojson")) ||
    selectedMunicipality?.paths?.wards?.find((p) => p.endsWith(".geojson"));
  const primaryKmlPath =
    selectedMunicipality?.paths?.wards?.find((p) => p.endsWith("/wards/wards.kml")) ||
    selectedMunicipality?.paths?.wards?.find((p) => p.endsWith(".kml"));
  const wardsDownloadUrl =
    activeEraObj?.raw_url ||
    rawGithubUrl(primaryWardsPath) ||
    selectedMunicipality?.links?.geometry_raw;
  const kmlDownloadUrl = rawGithubUrl(primaryKmlPath);
  const detailWardCount = loadedWards.length || null;

  return (
    <div className={`map-container ${isExpanded ? "map-container-expanded" : ""}`}>
      <div className="map-main-pane">
        <div className="map-toolbar">
          <div className="map-hint">
            <span className="map-hint-badge" aria-hidden="true">i</span>
            {detailLoading ? (
              <span>Loading full-precision wards...</span>
            ) : detailError ? (
              <span>
                Could not load wards ({detailError}).{" "}
                <button
                  type="button"
                  onClick={() => setRetryToken((n) => n + 1)}
                  className="inline-link-btn"
                >
                  Retry
                </button>
              </span>
            ) : locateNotice ? (
              <span>
                {locateNotice.text}
                {locateNotice.nearestId && (
                  <>
                    {" "}
                    <button
                      type="button"
                      className="inline-link-btn"
                      onClick={() => {
                        setLocateNotice(null);
                        onSelect(locateNotice.nearestId);
                      }}
                    >
                      Open {locateNotice.nearestName}
                    </button>
                  </>
                )}
              </span>
            ) : detailWardCount && selectedMunicipality ? (
              <span>
                <strong>{selectedMunicipality.name}</strong> — {detailWardCount} wards loaded (click any ward to inspect)
              </span>
            ) : (
              <span>Click any municipality or press / to search · paste lat, lng to find a ward</span>
            )}
          </div>

          <div className="map-toolbar-actions">
            {eras.length > 1 && (
              <div className="map-mode-group" role="group" aria-label="Ward era">
                {eras.map((era) => (
                  <button
                    key={era.key}
                    type="button"
                    className={`map-mode-btn ${activeEraKey === era.key ? "active" : ""}`}
                    onClick={() => setActiveEraKey(era.key)}
                  >
                    {era.label} ({era.wards})
                  </button>
                ))}
              </div>
            )}

            <div className="map-mode-group" role="group" aria-label="Map utilities">
              <button
                type="button"
                className={`map-mode-btn ${locating ? "active" : ""}`}
                onClick={handleLocateMe}
                title="Find your municipality and ward using GPS"
              >
                {locating ? "Locating..." : "Locate"}
              </button>
              {detailWardCount && (
                <button
                  type="button"
                  className={`map-mode-btn ${showLabels ? "active" : ""}`}
                  aria-pressed={showLabels}
                  onClick={() => setShowLabels((v) => !v)}
                  title="Toggle ward number labels"
                >
                  Labels
                </button>
              )}
            </div>

            <div className="map-mode-group" role="group" aria-label="Map basemap mode">
              {[
                ["minimal", "Minimal"],
                ["osm", "Streets"],
                ["satellite", "Satellite"]
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  className={`map-mode-btn ${basemap === key ? "active" : ""}`}
                  aria-pressed={basemap === key}
                  onClick={() => setBasemap(key)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="map-canvas" ref={mapHostRef} role="region" aria-label="Municipality boundary map" />

        {activeWard && (
          <div className="map-ward-bar" role="status">
            <div className="map-ward-bar-title">
              <strong>{activeWard.title}</strong>
              {activeWard.local ? <span className="muted"> · {activeWard.local}</span> : null}
            </div>
            <div className="map-ward-bar-meta">
              {activeWard.area ? <span>AREA {activeWard.area} KM²</span> : null}
              {activeWard.perimeter ? <span>PERIM {activeWard.perimeter} KM</span> : null}
              {activeWard.population ? <span>POP {activeWard.population.toLocaleString()}</span> : null}
              {activeWard.year ? <span>YEAR {activeWard.year}</span> : null}
              <button
                type="button"
                onClick={() => setActiveWard(null)}
                aria-label="Close ward info"
                className="ward-bar-close"
              >
                ×
              </button>
            </div>
          </div>
        )}
      </div>

      <aside className="map-sidebar" aria-live="polite">
        {selectedMunicipality && detailWardCount ? (
          <div className="sidebar-tabs" role="tablist" aria-label="Sidebar view">
            <button
              type="button"
              role="tab"
              aria-selected={sidebarTab === "cities"}
              className={`sidebar-tab-btn ${sidebarTab === "cities" ? "active" : ""}`}
              onClick={() => setSidebarTab("cities")}
            >
              Cities ({municipalities.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={sidebarTab === "wards"}
              className={`sidebar-tab-btn ${sidebarTab === "wards" ? "active" : ""}`}
              onClick={() => setSidebarTab("wards")}
            >
              Wards ({detailWardCount})
            </button>
          </div>
        ) : null}

        {sidebarTab === "wards" && detailWardCount ? (
          <>
            <div className="sidebar-controls">
              <div className="stat-label">
                Wards in {selectedMunicipality?.name} ({filteredWards.length})
              </div>
              <input
                type="search"
                className="sidebar-search"
                value={wardQuery}
                onChange={(e) => setWardQuery(e.target.value)}
                placeholder="Filter ward # or name..."
                aria-label="Filter wards"
              />
              <div className="sidebar-filter-row">
                {[
                  ["number", "Ward #"],
                  ["area_desc", "Largest"],
                  ["area_asc", "Smallest"]
                ].map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={`sidebar-filter-btn ${wardSort === key ? "active" : ""}`}
                    onClick={() => setWardSort(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sidebar-list-container">
              <ul className="sidebar-list">
                {filteredWards.map((w) => (
                  <li key={w.key}>
                    <button
                      type="button"
                      className={`sidebar-item ${activeWard?.key === w.key ? "selected" : ""}`}
                      onClick={() => focusWard(w, true)}
                    >
                      <span className="sidebar-item-name">
                        {w.title}
                        {w.local ? <span className="muted"> · {w.local}</span> : null}
                      </span>
                      <span className="sidebar-item-meta">
                        {w.area ? `${w.area.toFixed(1)} km²` : `#${w.shortLabel}`}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          </>
        ) : (
          <>
            <div className="sidebar-controls">
              <div className="stat-label">Select Municipality ({filteredSidebar.length})</div>
              <input
                ref={searchInputRef}
                type="search"
                className="sidebar-search"
                value={sidebarQuery}
                onChange={(e) => setSidebarQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && parsedCoords) {
                    e.preventDefault();
                    lookupCoordinates(parsedCoords.lat, parsedCoords.lng);
                  }
                }}
                placeholder="City, district, state or lat, lng..."
                aria-label="Filter municipalities or enter coordinates"
              />
              {parsedCoords && (
                <button
                  type="button"
                  className="btn btn-primary btn-small"
                  style={{ width: "100%", justifyContent: "center", fontSize: "0.68rem", padding: "0.42rem" }}
                  onClick={() => lookupCoordinates(parsedCoords.lat, parsedCoords.lng)}
                >
                  Find ward at {parsedCoords.lat.toFixed(4)}, {parsedCoords.lng.toFixed(4)}
                </button>
              )}
              <div className="sidebar-filter-row">
                {[
                  ["all", "All"],
                  ["corp", "Corps"],
                  ["mh", "Maharashtra"],
                  ["multi_era", "Multi-Era"]
                ].map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={`sidebar-filter-btn ${filterMode === key ? "active" : ""}`}
                    onClick={() => setFilterMode(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sidebar-list-container">
              <ul className="sidebar-list">
                {filteredSidebar.slice(0, visibleLimit).map((m) => (
                  <li key={m.id}>
                    <button
                      type="button"
                      className={`sidebar-item ${selectedId === m.id ? "selected" : ""}`}
                      onClick={() => onSelect(m.id)}
                    >
                      <span className="sidebar-item-name">{m.name}</span>
                      <span className="sidebar-item-meta">{m.stats?.ward_count || "?"}w</span>
                    </button>
                  </li>
                ))}
              </ul>
              {filteredSidebar.length > visibleLimit && (
                <button
                  type="button"
                  className="btn"
                  style={{ width: "100%", justifyContent: "center", marginTop: "0.5rem", padding: "0.45rem", fontSize: "0.72rem" }}
                  onClick={() => setVisibleLimit((n) => n + 80)}
                >
                  Load More ({filteredSidebar.length - visibleLimit})
                </button>
              )}
            </div>
          </>
        )}

        {selectedMunicipality ? (
          <div className="sidebar-details">
            <div className="stat-label">Selected</div>
            <h4 className="sidebar-details-title">{selectedMunicipality.name}</h4>
            <p className="muted sidebar-details-sub">
              {selectedMunicipality.district}, {selectedMunicipality.state}
              {detailWardCount ? ` · ${detailWardCount} wards` : ""}
            </p>

            <div className="sidebar-details-actions">
              <a
                href={wardsDownloadUrl}
                download
                className="btn btn-primary btn-small"
              >
                GeoJSON
              </a>
              {kmlDownloadUrl ? (
                <a href={kmlDownloadUrl} download className="btn btn-small">
                  KML
                </a>
              ) : null}
              <a
                href={treeGithubUrl(selectedMunicipality.paths?.root)}
                target="_blank"
                rel="noreferrer"
                className="btn btn-small"
              >
                Repo
              </a>
            </div>
          </div>
        ) : (
          <div className="sidebar-details" style={{ textAlign: "center", opacity: 0.65 }}>
            <p className="stat-label" style={{ margin: 0 }}>Select from list or map</p>
          </div>
        )}
      </aside>
    </div>
  );
}
