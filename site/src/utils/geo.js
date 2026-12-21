const REPO_RAW_BASE = "https://raw.githubusercontent.com/mahanvyakti/OS-Bhugol/main/";
const REPO_TREE_BASE = "https://github.com/mahanvyakti/OS-Bhugol/tree/main/";
const REPO_BLOB_BASE = "https://github.com/mahanvyakti/OS-Bhugol/blob/main/";

export function rawGithubUrl(relPath) {
  if (!relPath) return null;
  if (/^https?:\/\//i.test(relPath)) return relPath;
  return `${REPO_RAW_BASE}${relPath.replace(/^\/+/, "")}`;
}

export function treeGithubUrl(relPath) {
  if (!relPath) return null;
  if (/^https?:\/\//i.test(relPath)) return relPath;
  return `${REPO_TREE_BASE}${relPath.replace(/^\/+/, "")}`;
}

export function blobGithubUrl(relPath) {
  if (!relPath) return null;
  if (/^https?:\/\//i.test(relPath)) return relPath;
  return `${REPO_BLOB_BASE}${relPath.replace(/^\/+/, "")}`;
}

/**
 * Parse a "lat, lng" or "lat lng" coordinate string entered by a user.
 * Returns { lat, lng } if valid India/world bounds, otherwise null.
 */
export function parseLatLng(input) {
  if (!input) return null;
  const match = input.trim().match(/^(-?\d{1,2}(?:\.\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:\.\d+)?)$/);
  if (!match) return null;
  const lat = Number(match[1]);
  const lng = Number(match[2]);
  if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null;
  if (lat < -90 || lat > 90 || lng < -180 || lng > 180) return null;
  return { lat, lng };
}

function pointInRing(lng, lat, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const xi = ring[i][0];
    const yi = ring[i][1];
    const xj = ring[j][0];
    const yj = ring[j][1];
    const intersect =
      yi > lat !== yj > lat &&
      lng < ((xj - xi) * (lat - yi)) / (yj - yi + 1e-15) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

function pointInPolygonCoords(lng, lat, polygonCoords) {
  if (!polygonCoords?.length) return false;
  if (!pointInRing(lng, lat, polygonCoords[0])) return false;
  for (let i = 1; i < polygonCoords.length; i++) {
    if (pointInRing(lng, lat, polygonCoords[i])) return false;
  }
  return true;
}

export function pointInFeature(feature, lat, lng) {
  const geom = feature?.geometry;
  if (!geom) return false;
  if (geom.type === "Polygon") {
    return pointInPolygonCoords(lng, lat, geom.coordinates);
  }
  if (geom.type === "MultiPolygon") {
    for (const poly of geom.coordinates) {
      if (pointInPolygonCoords(lng, lat, poly)) return true;
    }
  }
  return false;
}

export function findFeatureContainingPoint(featureCollection, lat, lng) {
  const features = featureCollection?.features || [];
  for (let i = 0; i < features.length; i++) {
    if (pointInFeature(features[i], lat, lng)) {
      return { feature: features[i], index: i };
    }
  }
  return null;
}

export function haversineKm(lat1, lng1, lat2, lng2) {
  const R = 6371;
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLng = toRad(lng2 - lng1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

export function findNearestMunicipality(municipalities, lat, lng) {
  let best = null;
  let bestDist = Infinity;
  for (const m of municipalities || []) {
    const c = m?.map?.centroid;
    if (!c || !Number.isFinite(c.lat) || !Number.isFinite(c.lng)) continue;
    const d = haversineKm(lat, lng, c.lat, c.lng);
    if (d < bestDist) {
      bestDist = d;
      best = m;
    }
  }
  return best ? { municipality: best, distanceKm: bestDist } : null;
}

function ringBoundsAndArea(ring) {
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  let area2 = 0, cx = 0, cy = 0;
  for (let i = 0, len = ring.length; i < len; i++) {
    const [x0, y0] = ring[i];
    const [x1, y1] = ring[(i + 1) % len];
    if (x0 < minX) minX = x0;
    if (x0 > maxX) maxX = x0;
    if (y0 < minY) minY = y0;
    if (y0 > maxY) maxY = y0;
    const cross = x0 * y1 - x1 * y0;
    area2 += cross;
    cx += (x0 + x1) * cross;
    cy += (y0 + y1) * cross;
  }
  const absArea = Math.abs(area2) * 0.5;
  if (Math.abs(area2) > 1e-12) {
    const lng = cx / (3 * area2);
    const lat = cy / (3 * area2);
    if (pointInRing(lng, lat, ring)) {
      return { lat, lng, area: absArea };
    }
  }
  return { lat: (minY + maxY) / 2, lng: (minX + maxX) / 2, area: absArea };
}

export function computeFeatureCenter(feature) {
  const geom = feature?.geometry;
  if (!geom) return null;
  if (geom.type === "Polygon" && geom.coordinates?.[0]?.length) {
    const c = ringBoundsAndArea(geom.coordinates[0]);
    return [c.lat, c.lng];
  }
  if (geom.type === "MultiPolygon" && geom.coordinates?.length) {
    let best = null;
    for (const poly of geom.coordinates) {
      if (!poly?.[0]?.length) continue;
      const c = ringBoundsAndArea(poly[0]);
      if (!best || c.area > best.area) best = c;
    }
    if (best) return [best.lat, best.lng];
  }
  return null;
}

export function getWardKey(props, index) {
  const wn = props?.ward_number;
  if (wn !== undefined && wn !== null && String(wn).trim() !== "") {
    return `${String(wn).trim()}::${index}`;
  }
  return `idx::${index}`;
}

export function getWardInfo(props, index) {
  const p = props || {};
  const numStr =
    p.ward_number !== undefined && p.ward_number !== null && String(p.ward_number).trim() !== ""
      ? String(p.ward_number).trim()
      : "";
  const title =
    p.ward_name_en ||
    p.name ||
    (numStr ? `Ward ${numStr}` : `Ward ${index + 1}`);
  const local =
    p.ward_name_mr && p.ward_name_mr !== title ? p.ward_name_mr : "";
  const shortLabel = numStr || String(index + 1);
  const numericOrder = Number.parseInt(numStr.replace(/[^\d]/g, ""), 10);
  return {
    key: getWardKey(p, index),
    index,
    shortLabel,
    numericOrder: Number.isFinite(numericOrder) ? numericOrder : index + 100000,
    title,
    local,
    area: p.area_sq_km ? Number(p.area_sq_km) : null,
    perimeter: p.perimeter_km ? Number(p.perimeter_km) : null,
    population: p.population ? Number(p.population) : null,
    year: p.data_year || null
  };
}
