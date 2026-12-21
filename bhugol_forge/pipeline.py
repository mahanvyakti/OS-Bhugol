"""End-to-End BhugolForge Orchestrator with Self-Healing Strategy Escalator.

Supports:
  1. Single full-city map digitization (GeoPDF, Vector PDF, Road-Map Raster, Satellite Overview)
  2. Multi-file individual-ward map consensus fusion (e.g. Parbhani Ward 01..16 JPGs -> watertight city)
  3. Direct vector ingestion & normalization (GeoJSON / KML / Shapefile / ArcGIS REST)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from shapely.geometry import Polygon

from .config import GeorefTransform
from .conflate import conflate_wards_with_osm, fetch_osm_linear_network
from .export import build_ward_feature_collection, export_all_formats
from .flywheel import backproject_training_sample, record_recipe_outcome
from .georef import georeference_map, project_polygon_px_to_wgs84
from .intake import build_chrome_mask, intake_source
from .ocr_labels import assign_ward_numbers, extract_ward_labels_and_metadata
from .quality import TrustScoreReport, evaluate_trust_score, generate_micro_qa_html
from .vectorize import (
    extract_boundary_color_mask,
    extract_single_ward_polygon,
    fuse_multi_ward_polygons_wgs84,
    skeleton_to_planar_polygons,
)


def digitize_city_map(
    source_path: str | Path,
    city_bbox_lonlat: tuple[float, float, float, float],
    municipality_name_en: str,
    municipality_name_local: str,
    district: str,
    state: str,
    data_year: int,
    output_dir: str | Path,
    source_url: str = "",
    expected_wards: int | None = None,
    ward_system: str = "electoral",
    lgd_ulb_code: str | None = None,
    target_color: str = "auto_red",
    enable_osm_conflation: bool = True,
    write_shapefile: bool = True,
    target_max_dim: int = 3200,
) -> dict[str, Any]:
    """Run full 7-stage BhugolForge pipeline on a single full-city ward map."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    # Stage 0: Smart Intake & Archetype Triage
    intake = intake_source(source_path, target_max_dim=target_max_dim)
    assert intake.image_bgr is not None and intake.canvas is not None
    chrome_mask = build_chrome_mask(intake.image_bgr, intake.canvas)

    # Stage 3 (Pixel Space) with Autonomous Color-Strategy Escalation if ward count misses target
    color_cascade = [target_color, "auto_red_sat", "auto_magenta", "auto_blue", "auto_chroma"]
    best_px_set = None
    best_lmask = None
    chosen_color = target_color

    for col in color_cascade:
        bmask, lmask = extract_boundary_color_mask(intake.image_bgr, intake.canvas, chrome_mask, target_color=col)
        px_set = skeleton_to_planar_polygons(bmask, intake.canvas)
        if best_px_set is None or len(px_set.polygons) > len(best_px_set.polygons):
            best_px_set = px_set
            best_lmask = lmask
            chosen_color = col
        if expected_wards and abs(len(px_set.polygons) - expected_wards) <= max(1, int(expected_wards * 0.05)):
            break
        if not expected_wards and len(px_set.polygons) >= 4:
            break

    assert best_px_set is not None and best_px_set.polygons, f"No ward polygons extracted from {source_path}"

    # Stage 1: Lightweight OCR ward labels & scale bar prior
    doc_meta = extract_ward_labels_and_metadata(intake.image_bgr, intake.canvas, label_mask=best_lmask)
    numbered_px = assign_ward_numbers(best_px_set.polygons, doc_meta.ward_labels)

    # Stage 2: Zero-Click Georeferencing
    tf = georeference_map(intake, chrome_mask, city_bbox_lonlat, is_zoomed_single_ward=False)

    # Project all pixel polygons -> WGS84
    wards_wgs84: dict[int, Polygon] = {
        wnum: project_polygon_px_to_wgs84(poly_px, tf) for wnum, poly_px in numbered_px
    }

    # Stage 4: Shared-Arc OSM Physical-Feature Conflation
    osm_aligned_ratio = 0.0
    conflation_diag: dict[str, Any] = {"snapped": False}
    if enable_osm_conflation:
        cache_key = re.sub(r"[^a-z0-9]+", "_", f"{state}_{district}_{municipality_name_en}".lower()).strip("_")
        osm_feats = fetch_osm_linear_network(city_bbox_lonlat, cache_key=cache_key)
        wards_wgs84, conflation_diag = conflate_wards_with_osm(wards_wgs84, osm_feats, max_snap_m=15.0)
        osm_aligned_ratio = float(conflation_diag.get("aligned_ratio", 0.0))

    # Scale-bar consistency cross-check
    scale_err_pct = None
    if doc_meta.scale_bar_meters and doc_meta.scale_bar_px and tf.meters_per_px > 0:
        expected_m_px = doc_meta.scale_bar_meters / doc_meta.scale_bar_px
        scale_err_pct = abs(tf.meters_per_px - expected_m_px) / max(1e-6, expected_m_px) * 100.0

    # Stage 6: Deterministic Trust Score
    trust = evaluate_trust_score(
        ward_geoms=wards_wgs84,
        georef_transforms=[tf],
        expected_ward_count=expected_wards,
        osm_aligned_ratio=osm_aligned_ratio,
        scale_bar_error_pct=scale_err_pct,
    )

    # Stage 5 & 7: Build enriched FeatureCollection & export all formats
    fc = build_ward_feature_collection(
        ward_geoms=wards_wgs84,
        municipality_name_en=municipality_name_en,
        municipality_name_local=municipality_name_local,
        district=district,
        state=state,
        data_year=data_year,
        source_url=source_url,
        ward_system=ward_system,
        lgd_ulb_code=lgd_ulb_code,
    )
    written = export_all_formats(
        fc, out_path, write_shapefile=write_shapefile, write_topojson=True, write_boundary=True,
        municipality_meta={"name": municipality_name_en, "name_local": municipality_name_local, "type": "municipal_corporation"},
    )
    qa_html = generate_micro_qa_html(fc, trust, out_path / "review.html", title=f"{municipality_name_en} ({data_year}) QA")

    # Stage 6B: Self-Improving Flywheel update
    recipe_key = f"{state}_{intake.archetype}_{chosen_color}"
    record_recipe_outcome(recipe_key, intake.archetype, {"target_color": chosen_color, "georef_method": tf.method}, trust.trust_score)
    sample_id = re.sub(r"[^a-z0-9]+", "_", f"{municipality_name_en}_{data_year}".lower()).strip("_")
    backproject_training_sample(sample_id, intake.image_bgr, wards_wgs84, tf, trust.trust_score)

    report = {
        "municipality": municipality_name_en,
        "year": data_year,
        "archetype": intake.archetype,
        "georef": {
            "method": tf.method,
            "inliers": tf.inlier_count,
            "total_matches": tf.total_matches,
            "rmse_px": tf.rmse_px,
            "rmse_m": tf.rmse_m,
            "holdout_rmse_m": tf.holdout_rmse_m,
            "meters_per_px": tf.meters_per_px,
        },
        "conflation": conflation_diag,
        "trust": trust.to_dict(),
        "written_files": written,
        "review_html": str(qa_html),
    }
    (out_path / "run_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def fuse_individual_ward_maps(
    ward_image_paths: list[Path],
    city_bbox_lonlat: tuple[float, float, float, float],
    municipality_name_en: str,
    municipality_name_local: str,
    district: str,
    state: str,
    data_year: int,
    output_dir: str | Path,
    source_url: str = "",
    lgd_ulb_code: str | None = None,
    enable_osm_conflation: bool = True,
    write_shapefile: bool = True,
    target_max_dim: int = 2600,
) -> dict[str, Any]:
    """Digitize a folder of individual ward maps (like Parbhani Ward 01..16) and fuse into one watertight partition."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    raw_wards_wgs84: dict[int, Polygon] = {}
    transforms: list[GeorefTransform] = []
    per_ward_diag: list[dict[str, Any]] = []

    for idx, img_path in enumerate(sorted(ward_image_paths), start=1):
        m = re.search(r"ward[-_\s]*0*(\d+)", img_path.stem, re.IGNORECASE)
        wnum = int(m.group(1)) if m else idx

        intake = intake_source(img_path, target_max_dim=target_max_dim)
        assert intake.image_bgr is not None and intake.canvas is not None
        chrome_mask = build_chrome_mask(intake.image_bgr, intake.canvas)

        px_set = extract_single_ward_polygon(intake.image_bgr, intake.canvas, chrome_mask, target_color="auto_red_sat")
        if not px_set.polygons:
            per_ward_diag.append({"ward": wnum, "file": img_path.name, "status": "vectorize_failed"})
            continue

        try:
            tf = georeference_map(intake, chrome_mask, city_bbox_lonlat, is_zoomed_single_ward=True)
        except Exception as exc:
            per_ward_diag.append({"ward": wnum, "file": img_path.name, "status": f"georef_failed: {exc}"})
            continue

        poly_ll = project_polygon_px_to_wgs84(px_set.polygons[0], tf)
        raw_wards_wgs84[wnum] = poly_ll
        transforms.append(tf)
        per_ward_diag.append({
            "ward": wnum,
            "file": img_path.name,
            "status": "ok",
            "vec_method": px_set.method,
            "georef_method": tf.method,
            "inliers": tf.inlier_count,
            "holdout_rmse_m": tf.holdout_rmse_m,
        })

    # Multi-Map Consensus Fusion: eliminate pairwise overlaps & sliver gaps across independently digitized wards
    fused_wards = fuse_multi_ward_polygons_wgs84(raw_wards_wgs84)

    # Optional Stage 4: OSM Physical-Feature Conflation
    osm_aligned_ratio = 0.0
    conflation_diag: dict[str, Any] = {"snapped": False}
    if enable_osm_conflation and fused_wards:
        cache_key = re.sub(r"[^a-z0-9]+", "_", f"{state}_{district}_{municipality_name_en}".lower()).strip("_")
        osm_feats = fetch_osm_linear_network(city_bbox_lonlat, cache_key=cache_key)
        fused_wards, conflation_diag = conflate_wards_with_osm(fused_wards, osm_feats, max_snap_m=15.0)
        osm_aligned_ratio = float(conflation_diag.get("aligned_ratio", 0.0))

    trust = evaluate_trust_score(
        ward_geoms=fused_wards,
        georef_transforms=transforms,
        expected_ward_count=len(ward_image_paths),
        osm_aligned_ratio=osm_aligned_ratio,
    )

    fc = build_ward_feature_collection(
        ward_geoms=fused_wards,
        municipality_name_en=municipality_name_en,
        municipality_name_local=municipality_name_local,
        district=district,
        state=state,
        data_year=data_year,
        source_url=source_url,
        lgd_ulb_code=lgd_ulb_code,
    )
    written = export_all_formats(
        fc, out_path, write_shapefile=write_shapefile, write_topojson=True, write_boundary=True,
        municipality_meta={"name": municipality_name_en, "name_local": municipality_name_local, "type": "municipal_corporation"},
    )
    qa_html = generate_micro_qa_html(fc, trust, out_path / "review.html", title=f"{municipality_name_en} ({data_year}) Multi-Map Fusion QA")

    report = {
        "municipality": municipality_name_en,
        "year": data_year,
        "wards_input": len(ward_image_paths),
        "wards_extracted": len(fused_wards),
        "per_ward": per_ward_diag,
        "conflation": conflation_diag,
        "trust": trust.to_dict(),
        "written_files": written,
        "review_html": str(qa_html),
    }
    (out_path / "run_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report
