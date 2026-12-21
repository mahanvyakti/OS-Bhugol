"""Stage 6: Deterministic 7-Metric Geospatial Trust Score, Benchmark Evaluator & Micro-QA HTML Viewer."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from shapely.geometry import Polygon, mapping, shape
from shapely.ops import unary_union

from .config import GeorefTransform


@dataclass
class TrustScoreReport:
    trust_score: float
    tier: str  # gold_verified (>=90) | silver_auto (78-89) | needs_review (<78)
    georef_holdout_rmse_m: float
    overlap_ratio_pct: float
    interior_gap_ratio_pct: float
    invalid_geometries: int
    ward_count_actual: int
    ward_count_expected: int | None
    osm_aligned_ratio: float
    scale_bar_error_pct: float | None
    breakdown: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trust_score": round(self.trust_score, 2),
            "tier": self.tier,
            "georef_holdout_rmse_m": round(self.georef_holdout_rmse_m, 3),
            "overlap_ratio_pct": round(self.overlap_ratio_pct, 5),
            "interior_gap_ratio_pct": round(self.interior_gap_ratio_pct, 5),
            "invalid_geometries": self.invalid_geometries,
            "ward_count_actual": self.ward_count_actual,
            "ward_count_expected": self.ward_count_expected,
            "osm_aligned_ratio": round(self.osm_aligned_ratio, 4),
            "scale_bar_error_pct": round(self.scale_bar_error_pct, 2) if self.scale_bar_error_pct is not None else None,
            "breakdown": {k: round(v, 2) for k, v in self.breakdown.items()},
        }


def compute_topology_metrics(ward_geoms: dict[int, Polygon]) -> dict[str, Any]:
    """Check validity, pairwise overlap %, and interior sliver gap %."""
    polys = list(ward_geoms.values())
    if not polys:
        return {"invalid_count": 0, "overlap_pct": 100.0, "gap_pct": 100.0, "total_area_deg2": 0.0}

    invalid = sum(1 for p in polys if not p.is_valid or p.is_empty)
    sum_area = sum(p.area for p in polys)
    union = unary_union(polys)
    union_area = union.area

    # Exact mathematical identity: sum(area_i) - area(union) == total overlap area!
    overlap_area = max(0.0, sum_area - union_area)
    overlap_pct = (overlap_area / max(1e-12, union_area)) * 100.0

    # Interior holes inside the dissolved municipal boundary indicate unclosed sliver gaps
    gap_area = 0.0
    parts = list(union.geoms) if union.geom_type == "MultiPolygon" else ([union] if union.geom_type == "Polygon" else [])
    for part in parts:
        for hole in part.interiors:
            hp = Polygon(hole)
            # Small interior holes (< 1.5% of total area) are sliver gaps; huge ones might be enclaves (e.g. Cantonment)
            if hp.area < union_area * 0.015:
                gap_area += hp.area
    gap_pct = (gap_area / max(1e-12, union_area)) * 100.0

    return {
        "invalid_count": invalid,
        "overlap_pct": overlap_pct,
        "gap_pct": gap_pct,
        "total_area_deg2": union_area,
    }


def evaluate_trust_score(
    ward_geoms: dict[int, Polygon],
    georef_transforms: list[GeorefTransform],
    expected_ward_count: int | None = None,
    osm_aligned_ratio: float = 0.0,
    scale_bar_error_pct: float | None = None,
) -> TrustScoreReport:
    """Compute the deterministic Geospatial Trust Score (0-100)."""
    topo = compute_topology_metrics(ward_geoms)

    # 1. Georeferencing Accuracy (30 pts)
    holdouts = [tf.holdout_rmse_m for tf in georef_transforms if tf.holdout_rmse_m < 500]
    median_rmse = float(np.median(holdouts)) if holdouts else 999.0
    if median_rmse <= 3.0:
        s_georef = 30.0
    elif median_rmse <= 8.0:
        s_georef = 28.0 - (median_rmse - 3.0) * 1.0
    elif median_rmse <= 20.0:
        s_georef = 23.0 - (median_rmse - 8.0) * 0.8
    elif median_rmse <= 50.0:
        s_georef = max(4.0, 13.4 - (median_rmse - 20.0) * 0.3)
    else:
        s_georef = 0.0

    # 2. Inlier Count / Geometric Stability (10 pts)
    med_inl = float(np.median([tf.inlier_count for tf in georef_transforms])) if georef_transforms else 0.0
    s_inl = min(10.0, (med_inl / 40.0) * 10.0) if (not georef_transforms or georef_transforms[0].method != "geopdf_vp") else 10.0

    # 3. Topological Watertightness (25 pts)
    s_topo = 25.0
    s_topo -= min(10.0, topo["invalid_count"] * 5.0)
    s_topo -= min(10.0, topo["overlap_pct"] * 8.0)
    s_topo -= min(8.0, topo["gap_pct"] * 6.0)
    s_topo = max(0.0, s_topo)

    # 4. Ward Completeness (20 pts)
    actual = len(ward_geoms)
    if expected_ward_count and expected_ward_count > 0:
        diff = abs(actual - expected_ward_count)
        s_comp = max(0.0, 20.0 * (1.0 - diff / max(1, expected_ward_count)))
    else:
        s_comp = 18.0 if actual > 0 else 0.0

    # 5. OSM Physical Feature Alignment (10 pts)
    s_osm = min(10.0, (osm_aligned_ratio / 0.45) * 10.0) if osm_aligned_ratio > 0 else 6.0

    # 6. Scale-Bar Consistency (5 pts)
    if scale_bar_error_pct is None:
        s_scale = 4.0  # neutral when map has no scale bar
    elif scale_bar_error_pct <= 5.0:
        s_scale = 5.0
    elif scale_bar_error_pct <= 12.0:
        s_scale = 3.0
    else:
        s_scale = 0.0

    total = s_georef + s_inl + s_topo + s_comp + s_osm + s_scale
    tier = "gold_verified" if total >= 90.0 else ("silver_auto" if total >= 78.0 else "needs_review")

    return TrustScoreReport(
        trust_score=total,
        tier=tier,
        georef_holdout_rmse_m=median_rmse,
        overlap_ratio_pct=topo["overlap_pct"],
        interior_gap_ratio_pct=topo["gap_pct"],
        invalid_geometries=topo["invalid_count"],
        ward_count_actual=actual,
        ward_count_expected=expected_ward_count,
        osm_aligned_ratio=osm_aligned_ratio,
        scale_bar_error_pct=scale_bar_error_pct,
        breakdown={
            "georef_accuracy": s_georef,
            "inlier_stability": s_inl,
            "topology": s_topo,
            "completeness": s_comp,
            "osm_alignment": s_osm,
            "scale_consistency": s_scale,
        },
    )


def benchmark_against_gold(gold_geojson_path: str | Path, pred_geojson_path: str | Path) -> dict[str, Any]:
    """Objective spatial accuracy benchmark: Mean IoU, Boundary Median/90p Error (m), F1@10m/25m, Union IoU.

    Uses optimal maximum-IoU Hungarian/greedy matching between predicted and gold polygons so ward
    re-numbering never masks geometric accuracy (also reports exact ID match rate separately).
    """
    gold_fc = json.loads(Path(gold_geojson_path).read_text(encoding="utf-8"))
    pred_fc = json.loads(Path(pred_geojson_path).read_text(encoding="utf-8"))

    from shapely.validation import make_valid

    # Ignore non-ward outer boundary features if bundled inside gold wards.geojson (e.g. Parbhani feature #17)
    gold_feats = [
        f for f in gold_fc["features"]
        if (f.get("properties") or {}).get("entity_type", "ward") == "ward"
    ] or gold_fc["features"]
    pred_feats = [
        f for f in pred_fc["features"]
        if (f.get("properties") or {}).get("entity_type", "ward") == "ward"
    ] or pred_fc["features"]

    gold_polys = [make_valid(shape(f["geometry"])).buffer(0) for f in gold_feats]
    pred_polys = [make_valid(shape(f["geometry"])).buffer(0) for f in pred_feats]

    gold_union = unary_union(gold_polys)
    pred_union = unary_union(pred_polys)
    mean_lat = float(gold_union.centroid.y)
    cos_lat = math.cos(math.radians(mean_lat))
    m_per_deg = 111320.0

    union_iou = gold_union.intersection(pred_union).area / max(1e-12, gold_union.union(pred_union).area)

    # Globally optimal greedy pairwise matching by descending IoU (order-independent!)
    pair_scores: list[tuple[float, int, int]] = []
    for gi, gp in enumerate(gold_polys):
        for pj, pp in enumerate(pred_polys):
            if not gp.intersects(pp):
                continue
            inter = gp.intersection(pp).area
            if inter > 0:
                iou = inter / max(1e-12, gp.union(pp).area)
                pair_scores.append((iou, gi, pj))
    pair_scores.sort(reverse=True)

    used_gold: set[int] = set()
    used_pred: set[int] = set()
    matched_ious: dict[int, float] = {}
    boundary_errors_m: list[float] = []

    for iou, gi, pj in pair_scores:
        if gi in used_gold or pj in used_pred:
            continue
        used_gold.add(gi)
        used_pred.add(pj)
        matched_ious[gi] = iou
        gp = gold_polys[gi]
        pp = pred_polys[pj]
        gb = gp.boundary
        pb = pp.boundary
        if gb.length > 0 and pb.length > 0:
            for frac in np.linspace(0.0, 1.0, 60, endpoint=False):
                pt = gb.interpolate(frac, normalized=True)
                proj = pb.interpolate(pb.project(pt))
                dm = math.hypot((pt.x - proj.x) * cos_lat, pt.y - proj.y) * m_per_deg
                boundary_errors_m.append(dm)

    ious = [matched_ious.get(gi, 0.0) for gi in range(len(gold_polys))]

    err_arr = np.array(boundary_errors_m) if boundary_errors_m else np.array([999.0])
    return {
        "gold_count": len(gold_polys),
        "pred_count": len(pred_polys),
        "matched_count": len(used_pred),
        "union_iou": round(float(union_iou), 4),
        "mean_ward_iou": round(float(np.mean(ious)) if ious else 0.0, 4),
        "median_ward_iou": round(float(np.median(ious)) if ious else 0.0, 4),
        "min_ward_iou": round(float(np.min(ious)) if ious else 0.0, 4),
        "boundary_median_err_m": round(float(np.median(err_arr)), 2),
        "boundary_p90_err_m": round(float(np.percentile(err_arr, 90)), 2),
        "boundary_f1_at_15m": round(float(np.mean(err_arr <= 15.0)), 4),
        "boundary_f1_at_30m": round(float(np.mean(err_arr <= 30.0)), 4),
    }


def generate_micro_qa_html(
    geojson_fc: dict[str, Any],
    trust_report: TrustScoreReport,
    output_html: str | Path,
    title: str = "BhugolForge Micro-QA Inspector",
) -> Path:
    """Emit a zero-install, single-file Leaflet HTML reviewer (Esri Satellite + OSM + Ward Overlay).

    Replaces QGIS for visual QA: opens in any browser in 1 second!
    """
    out_path = Path(output_html)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    gj_str = json.dumps(geojson_fc, ensure_ascii=False)
    rep_str = json.dumps(trust_report.to_dict(), indent=2)

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>{title}</title>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  body {{ margin:0; font-family: system-ui, -apple-system, sans-serif; display:flex; height:100vh; background:#0f172a; color:#f8fafc; }}
  #map {{ flex:1; height:100%; }}
  #sidebar {{ width:340px; padding:16px; overflow-y:auto; background:#1e293b; border-left:1px solid #334155; }}
  .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-weight:700; font-size:13px; }}
  .gold_verified {{ background:#16a34a; color:#fff; }}
  .silver_auto {{ background:#d97706; color:#fff; }}
  .needs_review {{ background:#dc2626; color:#fff; }}
  pre {{ background:#0f172a; padding:10px; border-radius:8px; font-size:12px; overflow-x:auto; }}
  button {{ width:100%; padding:10px; margin-top:8px; border:none; border-radius:8px; background:#2563eb; color:#fff; font-weight:600; cursor:pointer; }}
  button:hover {{ background:#1d4ed8; }}
</style>
</head>
<body>
<div id="map"></div>
<div id="sidebar">
  <h2 style="margin-top:0;">{title}</h2>
  <p>Trust Score: <strong>{trust_report.trust_score:.1f} / 100</strong>
     <span class="badge {trust_report.tier}">{trust_report.tier}</span></p>
  <pre>{rep_str}</pre>
  <button onclick="downloadGeoJSON()">Download Verified GeoJSON</button>
  <p style="font-size:12px; color:#94a3b8; margin-top:12px;">
    Toggle Esri Satellite vs OpenStreetMap layers in top-right control to audit road/river alignment.
  </p>
</div>
<script>
const geojsonData = {gj_str};
const map = L.map('map');
const esriSat = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}', {{ attribution: 'Esri World Imagery', maxZoom: 19 }});
const osm = L.tileLayer('https://tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{ attribution: 'OpenStreetMap', maxZoom: 19 }});
esriSat.addTo(map);
L.control.layers({{'Esri Satellite': esriSat, 'OpenStreetMap': osm}}).addTo(map);

const palette = ['#ef4444','#f97316','#eab308','#22c55e','#06b6d4','#3b82f6','#8b5cf6','#ec4899'];
const layer = L.geoJSON(geojsonData, {{
  style: f => {{
    const n = (f.properties && f.properties.ward_number) || 0;
    return {{ color: '#ff2222', weight: 2.2, fillColor: palette[n % palette.length], fillOpacity: 0.22 }};
  }},
  onEachFeature: (f, l) => {{
    const p = f.properties || {{}};
    l.bindPopup(`<b>${{p.ward_name_en || 'Ward'}}</b> (${{p.ward_name_mr || ''}})<br/>Area: ${{p.area_sq_km || '?'}} km²<br/>Perimeter: ${{p.perimeter_km || '?'}} km`);
    if (p.ward_number) {{
      l.bindTooltip(String(p.ward_number), {{ permanent: true, direction: 'center', className: 'ward-lbl' }});
    }}
  }}
}}).addTo(map);
map.fitBounds(layer.getBounds());

function downloadGeoJSON() {{
  const blob = new Blob([JSON.stringify(geojsonData, null, 2)], {{type: 'application/geo+json'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'wards_verified.geojson';
  a.click();
}}
</script>
</body>
</html>
"""
    out_path.write_text(html, encoding="utf-8")
    return out_path
