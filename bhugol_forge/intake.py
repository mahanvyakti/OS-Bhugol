"""Stage 0: Smart Intake, 5-Archetype Triage, and Automatic Map Canvas Isolation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pymupdf
import pypdf

from .config import IntakeResult, MapCanvas

VECTOR_EXTENSIONS = {".geojson", ".json", ".kml", ".kmz", ".shp", ".gpkg", ".topojson"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp"}


def _inspect_geopdf(pdf_path: Path) -> dict[str, Any]:
    """Check ISO 32000 /VP geospatial viewport dictionaries inside a PDF."""
    info: dict[str, Any] = {"is_geopdf": False}
    try:
        reader = pypdf.PdfReader(str(pdf_path))
        if not reader.pages:
            return info
        page = reader.pages[0]
        vp = page.get("/VP")
        if not vp:
            return info
        vp_list = vp.get_object()
        if not isinstance(vp_list, list):
            vp_list = [vp_list]
        for entry in vp_list:
            vo = entry.get_object()
            measure = vo.get("/Measure")
            if not measure:
                continue
            m = measure.get_object()
            if str(m.get("/Subtype")) != "/GEO":
                continue
            gpts_raw = [float(x) for x in m.get("/GPTS", [])]
            lpts_raw = [float(x) for x in m.get("/LPTS", [0, 1, 0, 0, 1, 0, 1, 1])]
            bbox = tuple(float(x) for x in vo.get("/BBox", [0, 0, 0, 0]))
            gcs = m.get("/GCS")
            wkt = None
            epsg = None
            if gcs:
                gcs_obj = gcs.get_object()
                wkt = str(gcs_obj.get("/WKT")) if gcs_obj.get("/WKT") else None
                epsg = int(gcs_obj.get("/EPSG")) if gcs_obj.get("/EPSG") else None
            gpts = [(gpts_raw[i + 1], gpts_raw[i]) for i in range(0, len(gpts_raw) - 1, 2)]  # (lon, lat)
            lpts = [(lpts_raw[i], lpts_raw[i + 1]) for i in range(0, len(lpts_raw) - 1, 2)]
            if len(gpts) >= 3:
                info = {
                    "is_geopdf": True,
                    "crs": f"EPSG:{epsg}" if epsg else (wkt or "EPSG:4326"),
                    "gpts": gpts,
                    "lpts": lpts,
                    "bbox_pts": bbox,
                }
                return info
    except Exception:
        pass
    return info


def detect_map_canvas(image_bgr: np.ndarray) -> MapCanvas:
    """Isolate the map viewport from white borders, title banners, and side tables.

    Handles both:
      1. Framed poster maps (e.g. Pune 2025 PDF with crisp rectangular black map frame + right table)
      2. Satellite overlays with floating white title/table panels (e.g. Parbhani 2025 JPGs)
    """
    h, w = image_bgr.shape[:2]
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)

    # Strategy 1: Look for a large crisp rectangular border frame (like QGIS/ArcGIS print layouts)
    # Detect dark pixels forming long continuous horizontal & vertical frame lines
    dark = (gray < 80).astype(np.uint8)
    # Use morphological line opening to keep only long straight borders
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, w // 12), 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(40, h // 12)))
    h_lines = cv2.morphologyEx(dark, cv2.MORPH_OPEN, h_kernel)
    v_lines = cv2.morphologyEx(dark, cv2.MORPH_OPEN, v_kernel)
    grid = cv2.dilate(cv2.bitwise_or(h_lines, v_lines), np.ones((5, 5), np.uint8))

    # Find interior enclosed rectangles by inverting the line grid
    inv_grid = (1 - (grid > 0).astype(np.uint8)) * 255
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(inv_grid, connectivity=4)

    best_rect: tuple[int, int, int, int] | None = None
    best_score = 0.0
    total_area = float(w * h)

    for lbl in range(1, num_labels):
        rx, ry, rw, rh, area = stats[lbl]
        area_frac = area / total_area
        if area_frac < 0.28 or area_frac > 0.98:
            continue
        # Check rectangularity (fill ratio inside its bounding box)
        rect_ratio = area / max(1.0, float(rw * rh))
        if rect_ratio < 0.85:
            continue
        # Reject mostly-white panels (like a giant empty margin or pure white table)
        roi = gray[ry : ry + rh, rx : rx + rw]
        non_white_frac = float(np.mean(roi < 245))
        if non_white_frac < 0.08:
            continue
        score = area_frac * rect_ratio * (0.5 + non_white_frac)
        if score > best_score:
            best_score = score
            best_rect = (int(rx), int(ry), int(rx + rw), int(ry + rh))

    if best_rect is not None:
        x0, y0, x1, y1 = best_rect
        # Shrink slightly by 3px to stay cleanly inside frame strokes
        pad = 3
        return MapCanvas(
            x0=min(x1 - 10, x0 + pad),
            y0=min(y1 - 10, y0 + pad),
            x1=max(x0 + 10, x1 - pad),
            y1=max(y0 + 10, y1 - pad),
            full_width=w,
            full_height=h,
            detection_method="frame_rect",
        )

    # Strategy 2: Non-white content bounding box (e.g. Parbhani Google Earth full-bleed + bottom table)
    # Find largest contiguous non-white / textured region
    non_white = (gray < 242).astype(np.uint8)
    # Row/col density of textured non-white pixels (strip bottom white footer like Parbhani Appendix 1)
    row_density = non_white.mean(axis=1)
    col_density = non_white.mean(axis=0)
    # Also compute local texture (Laplacian) because satellite imagery has high texture whereas tables are flat white
    lap = cv2.Laplacian(cv2.resize(gray, (w // 4, h // 4)), cv2.CV_32F)
    tex = np.abs(lap)
    # Smooth texture map to find map region
    tex_row = tex.mean(axis=1)
    # Find contiguous top-to-bottom span with substantial non-white pixels (>35% non-white)
    valid_rows = np.where(row_density > 0.35)[0]
    valid_cols = np.where(col_density > 0.25)[0]
    if len(valid_rows) > h * 0.3 and len(valid_cols) > w * 0.3:
        # Trim bottom footer if there is a sharp drop into a mostly-white zone (like Parbhani bottom 18%)
        y0 = int(valid_rows[0])
        y1 = int(valid_rows[-1])
        # Scan upward from bottom for large white band (>55% white rows)
        for r in range(h - 1, int(h * 0.5), -1):
            if row_density[r] > 0.55:
                y1 = r
                break
        x0 = int(valid_cols[0])
        x1 = int(valid_cols[-1])
        return MapCanvas(
            x0=x0,
            y0=y0,
            x1=x1,
            y1=y1,
            full_width=w,
            full_height=h,
            detection_method="content_density",
        )

    return MapCanvas(0, 0, w, h, w, h, detection_method="full_image")


def build_chrome_mask(image_bgr: np.ndarray, canvas: MapCanvas) -> np.ndarray:
    """Return a uint8 mask (255 = valid map pixels, 0 = overlaid tables/headers/logos/stamps).

    Critical for Google Earth maps like Parbhani where Appendix 3 white table sits on top of the right side.
    """
    h, w = image_bgr.shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)
    mask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1] = 255

    # Detect large floating white/near-white rectangular panels inside the canvas (title boxes, tables, legends)
    roi = image_bgr[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    # Near-white: very low saturation, very high value
    near_white = ((hsv[:, :, 1] < 22) & (hsv[:, :, 2] > 235)).astype(np.uint8)

    # Check if base map itself is white-background (like Google Maps / Pune road map)
    white_frac = float(near_white.mean())
    if white_frac < 0.38:
        # Satellite or colored base map: use local block white-density so bright roofs NEVER merge,
        # while white title boxes, Appendix 3 right tables, and Appendix 1 bottom footers mask cleanly!
        block_white = cv2.blur(near_white.astype(np.float32), (31, 31))
        solid_panels = (block_white > 0.58).astype(np.uint8)
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(solid_panels, connectivity=8)
        canvas_area = float(canvas.width * canvas.height)
        for lbl in range(1, num_labels):
            rx, ry, rw, rh, area = stats[lbl]
            if area > canvas_area * 0.012:  # >= 1.2% of canvas area -> table / title panel
                pad = 8
                x0 = max(0, rx - pad)
                y0 = max(0, ry - pad)
                x1 = min(canvas.width, rx + rw + pad)
                y1 = min(canvas.height, ry + rh + pad)
                mask[canvas.y0 + y0 : canvas.y0 + y1, canvas.x0 + x0 : canvas.x0 + x1] = 0

    return mask


def classify_raster_style(image_bgr: np.ndarray, canvas: MapCanvas, chrome_mask: np.ndarray) -> tuple[str, dict[str, Any]]:
    """Distinguish Satellite-Backed Raster (A3) vs Road/Cartographic Map (A4)."""
    roi = image_bgr[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
    cm = chrome_mask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1] > 0
    if cm.sum() < 1000:
        cm = np.ones(roi.shape[:2], dtype=bool)

    # Subsample for fast stats
    step = max(1, min(roi.shape[0], roi.shape[1]) // 400)
    sample = roi[::step, ::step]
    cm_s = cm[::step, ::step]
    pixels = sample[cm_s]

    hsv = cv2.cvtColor(sample, cv2.COLOR_BGR2HSV)
    hsv_pix = hsv[cm_s]
    gray = cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY)

    # Metrics:
    # 1. Near-white flat background fraction (road maps like Pune have >40% light gray/white pixels)
    light_bg_frac = float(np.mean((hsv_pix[:, 1] < 28) & (hsv_pix[:, 2] > 215)))
    # 2. Local gradient/texture energy (satellite imagery has dense fine-grained texture everywhere)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad_mag = np.sqrt(gx * gx + gy * gy)
    textured_frac = float(np.mean(grad_mag[cm_s] > 18.0))
    # 3. Median brightness (satellite maps are darker/richer, median V ~ 80-165; road maps ~ 225-248)
    median_v = float(np.median(hsv_pix[:, 2]))

    diag = {
        "light_bg_frac": round(light_bg_frac, 4),
        "textured_frac": round(textured_frac, 4),
        "median_v": round(median_v, 1),
    }

    if light_bg_frac < 0.25 and textured_frac > 0.40 and median_v < 195:
        return "A3_SAT_RASTER", diag
    return "A4_ROAD_OR_CARTO_RASTER", diag


def intake_source(source_path: str | Path, target_max_dim: int = 4200, pdf_page: int = 0) -> IntakeResult:
    """Stage 0 entry point: inspect any file and return standardized IntakeResult."""
    path = Path(source_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"Source file not found: {path}")

    ext = path.suffix.lower()
    if ext in VECTOR_EXTENSIONS:
        return IntakeResult(source_path=path, archetype="A0_VECTOR")

    if ext == ".pdf":
        geopdf_info = _inspect_geopdf(path)
        doc = pymupdf.open(str(path))
        page = doc[pdf_page]
        drawings = page.get_drawings()
        images = page.get_images(full=True)

        # Render or extract crisp raster at optimal resolution (capped at target_max_dim for speed & RAM)
        rect = page.rect
        max_pts = max(rect.width, rect.height)
        scale = min(4.0, target_max_dim / max(1.0, max_pts))
        dpi = int(round(scale * 72))

        # If PDF is a single large embedded raster image (like Pune 2025: 5617x3973), extract directly or render cleanly
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        img_rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)

        canvas = detect_map_canvas(img_bgr)
        chrome_mask = build_chrome_mask(img_bgr, canvas)
        raster_style, style_diag = classify_raster_style(img_bgr, canvas, chrome_mask)

        if geopdf_info.get("is_geopdf"):
            archetype = "A1_GEOPDF"
        elif len(drawings) >= 50 and len(images) == 0:
            archetype = "A2_VECTOR_PDF"
        else:
            archetype = raster_style

        return IntakeResult(
            source_path=path,
            archetype=archetype,
            image_bgr=img_bgr,
            canvas=canvas,
            geopdf_crs=geopdf_info.get("crs"),
            geopdf_gpts=geopdf_info.get("gpts"),
            geopdf_lpts=geopdf_info.get("lpts"),
            geopdf_bbox_pts=geopdf_info.get("bbox_pts"),
            pdf_drawings=drawings if len(drawings) >= 50 else [],
            pdf_page_size=(float(rect.width), float(rect.height)),
            dpi_rendered=dpi,
            diagnostics={
                "pdf_images": len(images),
                "pdf_drawings": len(drawings),
                "rendered_shape": [int(img_bgr.shape[1]), int(img_bgr.shape[0])],
                "canvas": [canvas.x0, canvas.y0, canvas.x1, canvas.y1, canvas.detection_method],
                **style_diag,
            },
        )

    if ext in IMAGE_EXTENSIONS:
        # Read via numpy+imdecode so Windows paths with unicode/spaces always work
        data = np.fromfile(str(path), dtype=np.uint8)
        img_bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img_bgr is None:
            raise ValueError(f"Failed to decode image: {path}")
        # Downscale gigantic 90MB images gracefully if larger than target_max_dim while preserving crispness
        h, w = img_bgr.shape[:2]
        scale = 1.0
        if max(h, w) > target_max_dim:
            scale = target_max_dim / float(max(h, w))
            img_bgr = cv2.resize(img_bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

        canvas = detect_map_canvas(img_bgr)
        chrome_mask = build_chrome_mask(img_bgr, canvas)
        archetype, style_diag = classify_raster_style(img_bgr, canvas, chrome_mask)
        return IntakeResult(
            source_path=path,
            archetype=archetype,
            image_bgr=img_bgr,
            canvas=canvas,
            diagnostics={
                "original_shape": [w, h],
                "working_shape": [int(img_bgr.shape[1]), int(img_bgr.shape[0])],
                "downscale_factor": round(scale, 4),
                "canvas": [canvas.x0, canvas.y0, canvas.x1, canvas.y1, canvas.detection_method],
                **style_diag,
            },
        )

    raise ValueError(f"Unsupported file extension '{ext}' for {path}")
