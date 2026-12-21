"""Unit tests for BhugolForge core algorithms (triage, planar polygonize, fusion, export, trust score)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import cv2
import numpy as np
import shapefile
from shapely.geometry import Polygon

from bhugol_forge.config import GeorefTransform, MapCanvas, normalize_digits, to_marathi_numeral
from bhugol_forge.export import build_ward_feature_collection, export_all_formats, geodesic_area_perimeter_km
from bhugol_forge.intake import detect_map_canvas
from bhugol_forge.ocr_labels import assign_ward_numbers, DetectedLabel, parse_ward_number
from bhugol_forge.quality import compute_topology_metrics, evaluate_trust_score
from bhugol_forge.vectorize import fuse_multi_ward_polygons_wgs84, skeleton_to_planar_polygons


def test_marathi_numerals_and_parsing():
    assert to_marathi_numeral(1) == "०१"
    assert to_marathi_numeral(41) == "४१"
    assert normalize_digits("प्रभाग १५") == "प्रभाग 15"
    assert parse_ward_number("Ward No. 07") == 7
    assert parse_ward_number("१४") == 14


def test_planar_polygonize_watertight_grid():
    """Draw a synthetic 2x2 red ward grid -> must extract 4 watertight polygons with 0% overlap!"""
    img = np.zeros((400, 400), dtype=np.uint8)
    cv2.rectangle(img, (40, 40), (360, 360), 255, 3)
    cv2.line(img, (200, 40), (200, 360), 255, 3)
    cv2.line(img, (40, 200), (360, 200), 255, 3)
    canvas = MapCanvas(0, 0, 400, 400, 400, 400)
    res = skeleton_to_planar_polygons(img, canvas, min_ward_area_frac=0.05)
    assert len(res.polygons) == 4
    topo = compute_topology_metrics({i + 1: p for i, p in enumerate(res.polygons)})
    assert topo["invalid_count"] == 0
    assert topo["overlap_pct"] < 0.01


def test_multi_ward_fusion_removes_overlap():
    """Two slightly overlapping adjacent wards must fuse into 0% overlap cleanly."""
    p1 = Polygon([(73.80, 18.50), (73.8201, 18.50), (73.8201, 18.52), (73.80, 18.52), (73.80, 18.50)])
    p2 = Polygon([(73.8199, 18.50), (73.84, 18.50), (73.84, 18.52), (73.8199, 18.52), (73.8199, 18.50)])
    fused = fuse_multi_ward_polygons_wgs84({1: p1, 2: p2})
    topo = compute_topology_metrics(fused)
    assert topo["invalid_count"] == 0
    assert topo["overlap_pct"] < 0.05


def test_export_all_formats_roundtrip(tmp_path: Path):
    """Export GeoJSON, KML, TopoJSON, Shapefile ZIP, and dissolved boundary and verify UTF-8 Marathi."""
    p1 = Polygon([(73.80, 18.50), (73.82, 18.50), (73.82, 18.52), (73.80, 18.52), (73.80, 18.50)])
    p2 = Polygon([(73.82, 18.50), (73.84, 18.50), (73.84, 18.52), (73.82, 18.52), (73.82, 18.50)])
    area, perim = geodesic_area_perimeter_km(p1)
    assert 4.0 < area < 5.5
    assert 8.0 < perim < 10.0

    fc = build_ward_feature_collection(
        {1: p1, 2: p2},
        municipality_name_en="Test Municipal Corporation",
        municipality_name_local="चाचणी महानगरपालिका",
        district="Pune",
        state="Maharashtra",
        data_year=2025,
        source_url="https://example.gov.in",
        lgd_ulb_code="251234",
    )
    written = export_all_formats(fc, tmp_path)
    assert Path(written["geojson"]).is_file()
    assert Path(written["kml"]).is_file()
    assert Path(written["topojson"]).is_file()
    assert Path(written["shapefile_zip"]).is_file()
    assert Path(written["boundary_geojson"]).is_file()

    # Verify Shapefile ZIP contains all 5 mandatory files + readable UTF-8 Marathi
    with zipfile.ZipFile(written["shapefile_zip"]) as zf:
        names = set(zf.namelist())
        assert {"wards.shp", "wards.shx", "wards.dbf", "wards.prj", "wards.cpg"}.issubset(names)
        zf.extractall(tmp_path / "shp_check")
    sf = shapefile.Reader(str(tmp_path / "shp_check" / "wards.shp"), encoding="utf-8")
    assert len(sf.records()) == 2
    assert sf.record(0)["name_loc"] == "प्रभाग ०१"


def test_trust_score_gold_tier():
    p1 = Polygon([(73.80, 18.50), (73.82, 18.50), (73.82, 18.52), (73.80, 18.52), (73.80, 18.50)])
    tf = GeorefTransform(method="geopdf_vp", H_px_to_3857=np.eye(3), inlier_count=50, holdout_rmse_m=1.2)
    rep = evaluate_trust_score({1: p1}, [tf], expected_ward_count=1, osm_aligned_ratio=0.65, scale_bar_error_pct=2.0)
    assert rep.trust_score >= 95.0
    assert rep.tier == "gold_verified"


def test_canvas_frame_detection():
    img = np.full((600, 800, 3), 255, dtype=np.uint8)
    cv2.rectangle(img, (40, 80), (620, 540), (10, 10, 10), 4)
    # Add some map content inside the frame
    cv2.circle(img, (300, 300), 120, (200, 120, 80), -1)
    canvas = detect_map_canvas(img)
    assert canvas.detection_method == "frame_rect"
    assert abs(canvas.x0 - 40) < 12 and abs(canvas.x1 - 620) < 12
