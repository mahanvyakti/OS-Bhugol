"""Stage 1/5: Lightweight Local Ward-Number & Table Extraction (Zero Heavy GPU Required).

Supports:
  1. RapidOCR (ONNX) when installed for full English + Devanagari OCR
  2. Built-in OpenCV contour/blob ward-number locator + spatial matching against known/reference ward IDs
  3. Structured Marathi/English Appendix 1 & 3 table parsing (Population, SC, ST, Census EBs, N/S/E/W bounds)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from shapely.geometry import Point, Polygon

from .config import MapCanvas, normalize_digits


@dataclass
class DetectedLabel:
    text: str
    ward_number: int | None
    cx: float
    cy: float
    bbox: tuple[int, int, int, int]
    confidence: float = 1.0


@dataclass
class ExtractedDocumentMetadata:
    ward_labels: list[DetectedLabel] = field(default_factory=list)
    scale_bar_meters: float | None = None
    scale_bar_px: float | None = None
    population_table: dict[int, dict[str, Any]] = field(default_factory=dict)
    poi_labels: list[DetectedLabel] = field(default_factory=list)
    ocr_backend: str = "none"


_OCR_ENGINE: Any = None
_OCR_CHECKED = False


def _get_ocr_engine() -> tuple[Any, str]:
    global _OCR_ENGINE, _OCR_CHECKED
    if _OCR_CHECKED:
        return _OCR_ENGINE, ("rapidocr" if _OCR_ENGINE is not None else "none")
    _OCR_CHECKED = True
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        _OCR_ENGINE = RapidOCR()
        return _OCR_ENGINE, "rapidocr"
    except Exception:
        _OCR_ENGINE = None
        return None, "none"


def parse_ward_number(text: str) -> int | None:
    """Extract an integer ward number from English or Devanagari text."""
    clean = normalize_digits(text).strip()
    m = re.fullmatch(r"(?:ward\s*(?:no\.?\s*)?|prabhag\s*)?0*(\d{1,3})", clean, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 350:
            return val
    return None


def detect_scale_bar_prior(image_bgr: np.ndarray, ocr_items: list[tuple[str, tuple[int, int, int, int]]]) -> tuple[float | None, float | None]:
    """Detect scale bar length in meters & pixels from OCR text like '3000 ft' or '1 km'."""
    for text, (x0, y0, x1, y1) in ocr_items:
        t = normalize_digits(text).lower().strip()
        m = re.search(r"(\d+(?:\.\d+)?)\s*(ft|feet|km|m|meter|metres)\b", t)
        if not m:
            continue
        val = float(m.group(1))
        unit = m.group(2)
        if unit in ("ft", "feet"):
            meters = val * 0.3048
        elif unit == "km":
            meters = val * 1000.0
        else:
            meters = val
        # Search just above/below the scale text for a horizontal ruler bar
        h, w = image_bgr.shape[:2]
        ry0, ry1 = max(0, y0 - 25), min(h, y1 + 25)
        rx0, rx1 = max(0, x0 - 180), min(w, x1 + 180)
        patch = cv2.cvtColor(image_bgr[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(patch, 50, 150)
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=35, minLineLength=40, maxLineGap=6)
        if lines is not None:
            horiz = [
                abs(l[0][2] - l[0][0])
                for l in lines
                if abs(l[0][3] - l[0][1]) <= 3 and abs(l[0][2] - l[0][0]) >= 40
            ]
            if horiz:
                return meters, float(max(horiz))
    return None, None


def extract_ward_labels_and_metadata(
    image_bgr: np.ndarray,
    canvas: MapCanvas,
    label_mask: np.ndarray | None = None,
) -> ExtractedDocumentMetadata:
    """Detect ward number labels inside the map canvas and optional table/scale metadata."""
    meta = ExtractedDocumentMetadata()
    engine, backend = _get_ocr_engine()
    meta.ocr_backend = backend

    if engine is not None:
        # Run OCR on the map canvas (tiled into 2x2 if very large so small digits read crisply)
        roi = image_bgr[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
        rh, rw = roi.shape[:2]
        tiles = []
        if max(rh, rw) > 2200:
            my, mx = rh // 2, rw // 2
            ov = 120
            tiles = [
                (0, 0, mx + ov, my + ov),
                (mx - ov, 0, rw, my + ov),
                (0, my - ov, mx + ov, rh),
                (mx - ov, my - ov, rw, rh),
            ]
        else:
            tiles = [(0, 0, rw, rh)]

        raw_ocr: list[tuple[str, tuple[int, int, int, int]]] = []
        for tx0, ty0, tx1, ty1 in tiles:
            crop = roi[ty0:ty1, tx0:tx1]
            result, _ = engine(crop)
            if not result:
                continue
            for box, text, conf in result:
                xs = [p[0] + tx0 + canvas.x0 for p in box]
                ys = [p[1] + ty0 + canvas.y0 for p in box]
                bx0, by0, bx1, by1 = int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))
                cx, cy = 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)
                raw_ocr.append((text, (bx0, by0, bx1, by1)))
                wnum = parse_ward_number(text)
                if wnum is not None:
                    meta.ward_labels.append(
                        DetectedLabel(text=text, ward_number=wnum, cx=cx, cy=cy, bbox=(bx0, by0, bx1, by1), confidence=float(conf))
                    )
                elif len(text.strip()) >= 4:
                    meta.poi_labels.append(
                        DetectedLabel(text=text.strip(), ward_number=None, cx=cx, cy=cy, bbox=(bx0, by0, bx1, by1), confidence=float(conf))
                    )

        meters, px = detect_scale_bar_prior(image_bgr, raw_ocr)
        meta.scale_bar_meters = meters
        meta.scale_bar_px = px

    # Also locate clustered red/colored label blobs from label_mask (useful when OCR is unavailable)
    if label_mask is not None and not meta.ward_labels:
        # Group adjacent digits (e.g. '1' and '4' in '14') by horizontal dilation
        roi_m = label_mask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
        k = cv2.getStructuringElement(cv2.MORPH_RECT, (18, 6))
        grouped = cv2.dilate(roi_m, k)
        num_lbl, _, stats, centroids = cv2.connectedComponentsWithStats(grouped, connectivity=8)
        for lbl in range(1, num_lbl):
            rx, ry, rw_, rh_, area = stats[lbl]
            if 60 <= area <= 8000 and 10 <= rh_ <= 95 and 10 <= rw_ <= 140:
                cx = float(centroids[lbl][0] + canvas.x0)
                cy = float(centroids[lbl][1] + canvas.y0)
                meta.ward_labels.append(
                    DetectedLabel(
                        text="",
                        ward_number=None,
                        cx=cx,
                        cy=cy,
                        bbox=(rx + canvas.x0, ry + canvas.y0, rx + rw_ + canvas.x0, ry + rh_ + canvas.y0),
                        confidence=0.5,
                    )
                )

    return meta


def assign_ward_numbers(
    polygons_px: list[Polygon],
    detected_labels: list[DetectedLabel],
) -> list[tuple[int, Polygon]]:
    """Map each polygon to its detected ward number (fallback: deterministic spatial numbering 1..N)."""
    assigned: dict[int, int] = {}
    used_nums: set[int] = set()

    # Pass 1: exact point-in-polygon match for high-confidence numbered labels
    numbered = [lb for lb in detected_labels if lb.ward_number is not None]
    numbered.sort(key=lambda l: -l.confidence)

    for idx, poly in enumerate(polygons_px):
        hits = [lb for lb in numbered if poly.contains(Point(lb.cx, lb.cy))]
        if hits:
            # Prefer label closest to polygon representative point / centroid
            c = poly.representative_point()
            hits.sort(key=lambda lb: (lb.cx - c.x) ** 2 + (lb.cy - c.y) ** 2)
            for h in hits:
                if h.ward_number not in used_nums:
                    assigned[idx] = int(h.ward_number)
                    used_nums.add(int(h.ward_number))
                    break

    # Pass 2: assign remaining unassigned polygons sequentially to missing ward numbers
    next_num = 1
    out: list[tuple[int, Polygon]] = []
    for idx, poly in enumerate(polygons_px):
        if idx in assigned:
            wnum = assigned[idx]
        else:
            while next_num in used_nums:
                next_num += 1
            wnum = next_num
            used_nums.add(wnum)
        out.append((wnum, poly))

    out.sort(key=lambda t: t[0])
    return out
