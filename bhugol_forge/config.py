"""Global configuration, disk-safe cache paths (kept on workspace drive), and dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = REPO_ROOT / ".cache"
TILE_CACHE_DIR = CACHE_DIR / "tiles"
OSM_CACHE_DIR = CACHE_DIR / "osm"
BENCHMARK_DIR = REPO_ROOT / ".benchmarks"
TRAINING_BANK_DIR = REPO_ROOT / "training_bank"
RECIPES_PATH = Path(__file__).resolve().parent / "recipes.json"

USER_AGENT = "OS-Bhugol-BhugolForge/0.1 (https://github.com/mahanvyakti/OS-Bhugol)"

# Free tile providers (Web Mercator EPSG:3857)
TILE_PROVIDERS = {
    "esri_sat": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    "esri_street": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
    "osm_carto": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    "carto_voyager": "https://a.basemaps.cartocdn.com/rastertiles/voyager_nolabels/{z}/{x}/{y}.png",
}

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

MARATHI_DIGITS = str.maketrans("0123456789", "०१२३४५६७८९")
DEVANAGARI_TO_ASCII = str.maketrans("०१२३४५६७८९", "0123456789")


def to_marathi_numeral(num: int, pad: int = 2) -> str:
    return str(num).zfill(pad).translate(MARATHI_DIGITS)


def normalize_digits(text: str) -> str:
    return text.translate(DEVANAGARI_TO_ASCII)


@dataclass
class MapCanvas:
    """Isolated map viewport inside a full government map document."""
    x0: int
    y0: int
    x1: int
    y1: int
    full_width: int
    full_height: int
    detection_method: str = "frame_rect"

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0


@dataclass
class IntakeResult:
    """Result of Stage 0: Smart Intake & 5-Archetype Triage."""
    source_path: Path
    archetype: str  # A0_VECTOR | A1_GEOPDF | A2_VECTOR_PDF | A3_SAT_RASTER | A4_ROAD_OR_CARTO_RASTER
    image_bgr: Any = None  # numpy ndarray (H, W, 3) uint8
    canvas: MapCanvas | None = None
    geopdf_crs: str | None = None
    geopdf_gpts: list[tuple[float, float]] | None = None
    geopdf_lpts: list[tuple[float, float]] | None = None
    geopdf_bbox_pts: tuple[float, float, float, float] | None = None
    pdf_drawings: list[dict[str, Any]] = field(default_factory=list)
    pdf_page_size: tuple[float, float] | None = None
    dpi_rendered: int = 0
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass
class GeorefTransform:
    """Forward & inverse mapping between full-image pixel (u, v) and WGS84 (lon, lat)."""
    method: str  # geopdf | sat_homography | sat_tps | road_mercator_affine | road_homography | osm_chamfer
    # Homography H maps canvas/full pixel [u, v, 1] -> Web Mercator [X, Y, W] (EPSG:3857)
    H_px_to_3857: Any  # 3x3 numpy float64 matrix
    inlier_count: int = 0
    total_matches: int = 0
    rmse_px: float = 999.0
    rmse_m: float = 999.0
    holdout_rmse_m: float = 999.0
    meters_per_px: float = 0.0
    tps_model: Any = None  # Optional residual TPS interpolator
    gcps_px: list[tuple[float, float]] = field(default_factory=list)
    gcps_3857: list[tuple[float, float]] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)
