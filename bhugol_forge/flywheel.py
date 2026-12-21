"""Stage 6B: Cross-City Self-Improving Flywheel.

1. Style-Recipe Memory (`recipes.json`): Records winning georef/segmentation/conflation parameters per
   publisher archetype so future ULBs from the same state/template succeed on Attempt #1.
2. Back-Projected Auto-Labeled Training Bank (`training_bank/`): Projects verified WGS84 polygons
   backwards onto raw source rasters via inverse geotransform to generate pixel-perfect boundary &
   canvas segmentation masks with ZERO manual labeling — ready for Colab/Kaggle SegFormer fine-tuning.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from shapely.geometry import Polygon

from .config import GeorefTransform, RECIPES_PATH, TRAINING_BANK_DIR
from .georef import lonlat_to_3857


DEFAULT_RECIPES: dict[str, dict[str, Any]] = {
    "MH_SEC_2025_GoogleEarth_SingleWard": {
        "archetype": "A3_SAT_RASTER",
        "target_color": "auto_red_sat",
        "tile_provider": "esri_sat",
        "conflate_max_snap_m": 15.0,
        "success_count": 0,
        "avg_trust_score": 0.0,
    },
    "MH_PMC_2025_RoadMap_PDF": {
        "archetype": "A4_ROAD_OR_CARTO_RASTER",
        "target_color": "auto_red",
        "tile_provider": "carto_voyager",
        "conflate_max_snap_m": 15.0,
        "success_count": 0,
        "avg_trust_score": 0.0,
    },
    "GeoPDF_Exact": {
        "archetype": "A1_GEOPDF",
        "target_color": "auto_red",
        "tile_provider": "none",
        "conflate_max_snap_m": 10.0,
        "success_count": 0,
        "avg_trust_score": 0.0,
    },
}


def load_recipes() -> dict[str, dict[str, Any]]:
    if RECIPES_PATH.is_file():
        return json.loads(RECIPES_PATH.read_text(encoding="utf-8"))
    RECIPES_PATH.write_text(json.dumps(DEFAULT_RECIPES, indent=2), encoding="utf-8")
    return dict(DEFAULT_RECIPES)


def record_recipe_outcome(
    recipe_key: str,
    archetype: str,
    params: dict[str, Any],
    trust_score: float,
) -> None:
    """Update Style-Recipe Memory whenever a run achieves gold_verified / silver_auto."""
    if trust_score < 80.0:
        return
    recipes = load_recipes()
    entry = recipes.get(recipe_key, {"archetype": archetype, "success_count": 0, "avg_trust_score": 0.0})
    n = int(entry.get("success_count", 0))
    prev_avg = float(entry.get("avg_trust_score", 0.0))
    new_avg = (prev_avg * n + trust_score) / (n + 1)
    entry.update(params)
    entry["archetype"] = archetype
    entry["success_count"] = n + 1
    entry["avg_trust_score"] = round(new_avg, 2)
    entry["last_updated"] = datetime.now().strftime("%Y-%m-%d")
    recipes[recipe_key] = entry
    RECIPES_PATH.write_text(json.dumps(recipes, indent=2), encoding="utf-8")


def backproject_training_sample(
    sample_id: str,
    image_bgr: np.ndarray,
    ward_geoms_wgs84: dict[int, Polygon],
    tf: GeorefTransform,
    trust_score: float,
    min_trust: float = 90.0,
) -> Path | None:
    """Generate pixel-perfect ground-truth boundary mask by back-projecting verified WGS84 polygons."""
    if trust_score < min_trust:
        return None
    try:
        H_inv = np.linalg.inv(tf.H_px_to_3857)
    except np.linalg.LinAlgError:
        return None

    h, w = image_bgr.shape[:2]
    boundary_mask = np.zeros((h, w), dtype=np.uint8)
    instance_mask = np.zeros((h, w), dtype=np.uint16)

    for wid, poly in ward_geoms_wgs84.items():
        pts_ll = list(poly.exterior.coords)
        pts_3857 = np.array([lonlat_to_3857(lon, lat) for lon, lat in pts_ll], dtype=np.float64)
        hom = np.hstack([pts_3857, np.ones((len(pts_3857), 1))])
        px = (H_inv @ hom.T).T
        px = px[:, :2] / px[:, 2:3]
        pts_i = np.round(px).astype(np.int32).reshape(-1, 1, 2)
        cv2.fillPoly(instance_mask, [pts_i], int(wid))
        cv2.polylines(boundary_mask, [pts_i], isClosed=True, color=255, thickness=3)

    sample_dir = TRAINING_BANK_DIR / sample_id
    sample_dir.mkdir(parents=True, exist_ok=True)
    # Save compact 1024px-max training pair so disk stays tiny on D:
    scale = min(1.0, 1024.0 / float(max(h, w)))
    nw, nh = int(w * scale), int(h * scale)
    cv2.imwrite(str(sample_dir / "image.jpg"), cv2.resize(image_bgr, (nw, nh)), [cv2.IMWRITE_JPEG_QUALITY, 88])
    cv2.imwrite(str(sample_dir / "boundary_mask.png"), cv2.resize(boundary_mask, (nw, nh), interpolation=cv2.INTER_NEAREST))
    (sample_dir / "meta.json").write_text(
        json.dumps({"sample_id": sample_id, "trust_score": round(trust_score, 2), "wards": len(ward_geoms_wgs84), "method": tf.method}, indent=2),
        encoding="utf-8",
    )
    return sample_dir
