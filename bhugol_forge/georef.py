"""Stage 2: 4-Tier Zero-Click Georeferencing Cascade (CPU-Fast, Zero-QGIS).

Tiers:
  Tier 1: Exact GeoPDF /VP viewport transform (0m warp error)
  Tier 2: Satellite-to-Satellite coarse-to-fine RootSIFT + USAC_MAGSAC Homography (+ optional TPS)
          against cached Esri World Imagery XYZ tiles (handles zoomed individual ward maps!)
  Tier 3: Road/Cartographic multi-scale structure & waterbody registration against Carto Voyager /
          OSM tiles + USAC_MAGSAC Homography + OSM distance-transform sub-pixel refinement
"""

from __future__ import annotations

import concurrent.futures
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import requests
from pyproj import Transformer
from scipy.interpolate import RBFInterpolator

from .config import (
    GeorefTransform,
    IntakeResult,
    MapCanvas,
    TILE_CACHE_DIR,
    TILE_PROVIDERS,
    USER_AGENT,
)

# Web Mercator <-> WGS84 transformers (always_xy=True => (lon, lat))
_TO_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
_TO_4326 = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
_ORIGIN_SHIFT = 20037508.342789244  # pi * 6378137.0


def lonlat_to_3857(lon: float, lat: float) -> tuple[float, float]:
    x, y = _TO_3857.transform(lon, lat)
    return float(x), float(y)


def merc3857_to_lonlat(x: float, y: float) -> tuple[float, float]:
    lon, lat = _TO_4326.transform(x, y)
    return float(lon), float(lat)


def lonlat_to_tile(lon: float, lat: float, zoom: int) -> tuple[int, int]:
    n = 2**zoom
    x = int((lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(max(-85.0511, min(85.0511, lat)))
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def tile_bounds_3857(tx: int, ty: int, zoom: int) -> tuple[float, float, float, float]:
    """Return (xmin, ymin, xmax, ymax) in EPSG:3857 for XYZ tile (tx, ty, zoom)."""
    n = 2**zoom
    tile_span = (2.0 * _ORIGIN_SHIFT) / n
    xmin = -_ORIGIN_SHIFT + tx * tile_span
    xmax = xmin + tile_span
    ymax = _ORIGIN_SHIFT - ty * tile_span
    ymin = ymax - tile_span
    return xmin, ymin, xmax, ymax


def _download_single_tile(provider: str, z: int, x: int, y: int) -> tuple[int, int, np.ndarray | None]:
    cache_path = TILE_CACHE_DIR / provider / str(z) / str(x) / f"{y}.img"
    if cache_path.is_file() and cache_path.stat().st_size > 200:
        arr = np.fromfile(str(cache_path), dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is not None:
            return x, y, img

    url = TILE_PROVIDERS[provider].format(z=z, x=x, y=y)
    headers = {"User-Agent": USER_AGENT}
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 200 and len(resp.content) > 200:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(resp.content)
            arr = np.frombuffer(resp.content, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            return x, y, img
    except Exception:
        pass
    return x, y, None


def fetch_tile_mosaic(
    bbox_lonlat: tuple[float, float, float, float],
    zoom: int,
    provider: str = "esri_sat",
    max_tiles: int = 160,
) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """Download & stitch a cached XYZ tile mosaic in EPSG:3857.

    Returns:
        mosaic_bgr: uint8 (H, W, 3) image
        bounds_3857: (xmin, ymin, xmax, ymax) exact Web Mercator extent of the mosaic
    """
    min_lon, min_lat, max_lon, max_lat = bbox_lonlat
    # Clamp zoom automatically so we never download excessive tiles
    while zoom > 10:
        tx0, ty0 = lonlat_to_tile(min_lon, max_lat, zoom)
        tx1, ty1 = lonlat_to_tile(max_lon, min_lat, zoom)
        nx_t = tx1 - tx0 + 1
        ny_t = ty1 - ty0 + 1
        if nx_t * ny_t <= max_tiles:
            break
        zoom -= 1

    tx0, ty0 = lonlat_to_tile(min_lon, max_lat, zoom)
    tx1, ty1 = lonlat_to_tile(max_lon, min_lat, zoom)
    nx_t = tx1 - tx0 + 1
    ny_t = ty1 - ty0 + 1

    mosaic = np.full((ny_t * 256, nx_t * 256, 3), 240, dtype=np.uint8)
    coords = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_download_single_tile, provider, zoom, tx, ty) for tx, ty in coords]
        for fut in concurrent.futures.as_completed(futs):
            tx, ty, img = fut.result()
            if img is not None:
                if img.shape[0] != 256 or img.shape[1] != 256:
                    img = cv2.resize(img, (256, 256))
                ox = (tx - tx0) * 256
                oy = (ty - ty0) * 256
                mosaic[oy : oy + 256, ox : ox + 256] = img

    xmin, _, _, ymax = tile_bounds_3857(tx0, ty0, zoom)
    _, ymin, xmax, _ = tile_bounds_3857(tx1, ty1, zoom)
    return mosaic, (xmin, ymin, xmax, ymax)


def _rootsift_detect_and_compute(gray: np.ndarray, mask: np.ndarray | None = None, nfeatures: int = 8000):
    """Extract RootSIFT descriptors (L1-normalized + sqrt — markedly superior on satellite/maps)."""
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
    enh = clahe.apply(gray)
    sift = cv2.SIFT_create(nfeatures=nfeatures, contrastThreshold=0.025, edgeThreshold=12)
    kps, desc = sift.detectAndCompute(enh, mask)
    if desc is None or len(kps) == 0:
        return [], None
    desc = desc.astype(np.float32)
    desc /= (desc.sum(axis=1, keepdims=True) + 1e-7)
    desc = np.sqrt(desc)
    return kps, desc


def _match_rootsift(desc1: np.ndarray, desc2: np.ndarray, ratio: float = 0.78) -> list[tuple[int, int, float]]:
    """FLANN KD-tree Lowe ratio match (fast on CPU even for 10,000+ keypoints)."""
    if desc1 is None or desc2 is None or len(desc1) < 8 or len(desc2) < 8:
        return []
    index_params = dict(algorithm=1, trees=5)  # FLANN_INDEX_KDTREE = 1
    search_params = dict(checks=64)
    flann = cv2.FlannBasedMatcher(index_params, search_params)
    knn = flann.knnMatch(desc1, desc2, k=2)
    good: list[tuple[int, int, float]] = []
    for pair in knn:
        if len(pair) < 2:
            continue
        m, n = pair
        if m.distance < ratio * n.distance:
            good.append((m.queryIdx, m.trainIdx, float(m.distance)))
    return good


def _mosaic_px_to_3857_matrix(mosaic_w: int, mosaic_h: int, bounds_3857: tuple[float, float, float, float]) -> np.ndarray:
    xmin, ymin, xmax, ymax = bounds_3857
    sx = (xmax - xmin) / float(mosaic_w)
    sy = -(ymax - ymin) / float(mosaic_h)
    return np.array(
        [
            [sx, 0.0, xmin],
            [0.0, sy, ymax],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )


def _compute_holdout_rmse_m(
    src_px: np.ndarray,
    dst_3857: np.ndarray,
    lat_deg: float,
    use_affine: bool = False,
    k_folds: int = 5,
) -> float:
    """Honest K-fold hold-out cross-validation RMSE in ground meters."""
    n = len(src_px)
    if n < 12:
        return 999.0
    cos_lat = math.cos(math.radians(lat_deg))
    rng = np.random.default_rng(42)
    idx = rng.permutation(n)
    errs_sq: list[float] = []

    for fold in range(k_folds):
        val_idx = idx[fold::k_folds]
        tr_idx = np.setdiff1d(idx, val_idx)
        if len(tr_idx) < 6 or len(val_idx) == 0:
            continue
        if use_affine:
            M, _ = cv2.estimateAffine2D(src_px[tr_idx], dst_3857[tr_idx], method=cv2.RANSAC, ransacReprojThreshold=15.0)
            if M is None:
                continue
            H = np.vstack([M, [0.0, 0.0, 1.0]])
        else:
            H, _ = cv2.findHomography(src_px[tr_idx], dst_3857[tr_idx], cv2.USAC_MAGSAC, 15.0)
            if H is None:
                continue
        pts_h = np.hstack([src_px[val_idx], np.ones((len(val_idx), 1))])
        pred = (H @ pts_h.T).T
        pred = pred[:, :2] / pred[:, 2:3]
        diff_m = (pred - dst_3857[val_idx]) * cos_lat
        d2 = np.sum(diff_m**2, axis=1)
        errs_sq.extend(d2.tolist())

    if not errs_sq:
        return 999.0
    # Trimmed RMS (90th percentile robust to single residual outlier)
    arr = np.sort(np.array(errs_sq))
    trim = arr[: max(1, int(len(arr) * 0.92))]
    return float(np.sqrt(np.mean(trim)))


def project_points_px_to_wgs84(pts_px: np.ndarray, tf: GeorefTransform) -> np.ndarray:
    """Project (N, 2) full-image pixel coords to (N, 2) WGS84 (lon, lat)."""
    arr = np.asarray(pts_px, dtype=np.float64)
    ones = np.ones((len(arr), 1), dtype=np.float64)
    hom = np.hstack([arr, ones])
    p3857 = (tf.H_px_to_3857 @ hom.T).T
    xy = p3857[:, :2] / p3857[:, 2:3]
    if tf.tps_model is not None:
        xy = xy + tf.tps_model(arr)
    lons, lats = _TO_4326.transform(xy[:, 0], xy[:, 1])
    return np.column_stack([lons, lats])


def project_polygon_px_to_wgs84(poly_px, tf: GeorefTransform):
    """Project a Shapely Polygon in pixel space to WGS84 (lon, lat) Polygon."""
    from shapely.geometry import Polygon

    ext_px = np.asarray(poly_px.exterior.coords, dtype=np.float64)
    ext_ll = project_points_px_to_wgs84(ext_px, tf)
    holes = []
    for interior in poly_px.interiors:
        h_px = np.asarray(interior.coords, dtype=np.float64)
        h_ll = project_points_px_to_wgs84(h_px, tf)
        holes.append(h_ll.tolist())
    return Polygon(ext_ll.tolist(), holes)


def _mask_out_red_overlays(img_bgr: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    """Remove vivid red boundary strokes & annotations from the matching mask."""
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    b, g, r = cv2.split(img_bgr)
    red_excess = r.astype(np.int16) - np.maximum(g.astype(np.int16), b.astype(np.int16))
    is_red = ((hsv[:, :, 0] <= 14) | (hsv[:, :, 0] >= 164)) & (hsv[:, :, 1] >= 75) & (red_excess >= 30)
    red_dil = cv2.dilate(is_red.astype(np.uint8) * 255, np.ones((7, 7), np.uint8))
    clean = valid_mask.copy()
    clean[red_dil > 0] = 0
    return clean


def _georef_geopdf(intake: IntakeResult) -> GeorefTransform:
    """Tier 1: Exact ISO 32000 /VP geospatial viewport matrix."""
    assert intake.geopdf_gpts and intake.geopdf_lpts and intake.geopdf_bbox_pts and intake.pdf_page_size
    pw, ph = intake.pdf_page_size
    ih, iw = intake.image_bgr.shape[:2]
    sx_img = iw / pw
    sy_img = ih / ph
    bx0, by0, bx1, by1 = intake.geopdf_bbox_pts
    bw, bh = bx1 - bx0, by1 - by0

    src_px = []
    dst_3857 = []
    for (lx, ly), (lon, lat) in zip(intake.geopdf_lpts, intake.geopdf_gpts):
        # PDF origin is bottom-left; image origin is top-left
        pdf_x = bx0 + lx * bw
        pdf_y = by0 + ly * bh
        u = pdf_x * sx_img
        v = (ph - pdf_y) * sy_img
        x3857, y3857 = lonlat_to_3857(lon, lat)
        src_px.append([u, v])
        dst_3857.append([x3857, y3857])

    src_arr = np.array(src_px, dtype=np.float64)
    dst_arr = np.array(dst_3857, dtype=np.float64)
    H, _ = cv2.findHomography(src_arr, dst_arr, 0)
    mean_lat = float(np.mean([lat for _, lat in intake.geopdf_gpts]))
    m_per_px = float(np.sqrt(abs(np.linalg.det(H[:2, :2]))) * math.cos(math.radians(mean_lat)))
    return GeorefTransform(
        method="geopdf_vp",
        H_px_to_3857=H,
        inlier_count=len(src_px),
        total_matches=len(src_px),
        rmse_px=0.0,
        rmse_m=0.0,
        holdout_rmse_m=0.0,
        meters_per_px=m_per_px,
        gcps_px=[(p[0], p[1]) for p in src_px],
        gcps_3857=[(p[0], p[1]) for p in dst_3857],
    )


def _match_against_mosaic(
    map_gray: np.ndarray,
    map_mask: np.ndarray,
    canvas: MapCanvas,
    mosaic_bgr: np.ndarray,
    bounds_3857: tuple[float, float, float, float],
    mean_lat: float,
    prefer_affine: bool = False,
    nfeatures_map: int = 8000,
    nfeatures_ref: int = 16000,
    use_edge_channel: bool = False,
) -> GeorefTransform | None:
    """Match a map canvas against a Web Mercator reference tile mosaic via RootSIFT + USAC_MAGSAC."""
    mh, mw = mosaic_bgr.shape[:2]
    ref_gray = cv2.cvtColor(mosaic_bgr, cv2.COLOR_BGR2GRAY)

    # Optional edge/structure enhancement (crucial for matching Google Maps <-> Carto/OSM!)
    if use_edge_channel:
        def _struct(g: np.ndarray) -> np.ndarray:
            blur = cv2.GaussianBlur(g, (3, 3), 0)
            gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
            mag = np.sqrt(gx * gx + gy * gy)
            mag = np.clip(mag * 1.8, 0, 255).astype(np.uint8)
            return cv2.addWeighted(g, 0.35, mag, 0.65, 0)

        map_proc = _struct(map_gray)
        ref_proc = _struct(ref_gray)
    else:
        map_proc = map_gray
        ref_proc = ref_gray

    # Match across a multi-scale query pyramid so zoomed ward crops ALWAYS overlap reference tile octaves!
    best_local: GeorefTransform | None = None
    max_dim_map = float(max(map_proc.shape[:2]))
    target_dims = [d for d in (1350, 950, 1800) if d <= max_dim_map * 1.1] or [int(max_dim_map)]

    kp_r, desc_r = _rootsift_detect_and_compute(ref_proc, None, nfeatures=nfeatures_ref)
    if desc_r is None:
        return None
    M_ref = _mosaic_px_to_3857_matrix(mw, mh, bounds_3857)

    for tdim in target_dims:
        map_scale = min(1.0, float(tdim) / max_dim_map)
        if map_scale < 0.99:
            map_small = cv2.resize(
                map_proc,
                (int(map_proc.shape[1] * map_scale), int(map_proc.shape[0] * map_scale)),
                interpolation=cv2.INTER_AREA,
            )
            mask_small = cv2.resize(map_mask, (map_small.shape[1], map_small.shape[0]), interpolation=cv2.INTER_NEAREST)
        else:
            map_small = map_proc
            mask_small = map_mask

        kp_m, desc_m = _rootsift_detect_and_compute(map_small, mask_small, nfeatures=nfeatures_map)
        if desc_m is None:
            continue

        matches = _match_rootsift(desc_m, desc_r, ratio=0.82)
        if len(matches) < 10:
            continue

        # Full-image pixel coords of matched map keypoints
        src_pts = np.array(
            [[kp_m[qi].pt[0] / map_scale + canvas.x0, kp_m[qi].pt[1] / map_scale + canvas.y0] for qi, _, _ in matches],
            dtype=np.float64,
        )
        ref_pts_px = np.array([[kp_r[ti].pt[0], kp_r[ti].pt[1]] for _, ti, _ in matches], dtype=np.float64)

        ref_hom = np.hstack([ref_pts_px, np.ones((len(ref_pts_px), 1))])
        dst_3857 = (M_ref @ ref_hom.T).T[:, :2]

        if prefer_affine:
            M_aff, inl_mask = cv2.estimateAffinePartial2D(
                src_pts, ref_pts_px, method=cv2.RANSAC, ransacReprojThreshold=7.0, maxIters=5000, confidence=0.999
            )
            if M_aff is None:
                continue
            H_px = np.vstack([M_aff, [0.0, 0.0, 1.0]])
        else:
            H_px, inl_mask = cv2.findHomography(
                src_pts, ref_pts_px, cv2.USAC_MAGSAC, ransacReprojThreshold=7.5, maxIters=5000, confidence=0.999
            )
            if H_px is None:
                continue

        inl = inl_mask.ravel().astype(bool)
        n_inl = int(inl.sum())
        if n_inl < 10:
            continue

        src_inl = src_pts[inl]
        ref_inl = ref_pts_px[inl]
        dst_inl = dst_3857[inl]

        if prefer_affine:
            M_ref_aff, _ = cv2.estimateAffine2D(src_inl, ref_inl, method=cv2.LMEDS)
            if M_ref_aff is not None:
                H_px = np.vstack([M_ref_aff, [0.0, 0.0, 1.0]])
        else:
            H_ref, _ = cv2.findHomography(src_inl, ref_inl, 0)
            if H_ref is not None:
                H_px = H_ref

        H_3857 = M_ref @ H_px
        # Compute exact projective Jacobian at canvas center (immune to large EPSG:3857 translation terms!)
        cx_c = 0.5 * (canvas.x0 + canvas.x1)
        cy_c = 0.5 * (canvas.y0 + canvas.y1)
        eps_j = 10.0
        j_pts = np.array([[cx_c, cy_c, 1.0], [cx_c + eps_j, cy_c, 1.0], [cx_c, cy_c + eps_j, 1.0]], dtype=np.float64)
        j_3857 = (H_3857 @ j_pts.T).T
        j_xy = j_3857[:, :2] / j_3857[:, 2:3]
        J_mat = np.column_stack([(j_xy[1] - j_xy[0]) / eps_j, (j_xy[2] - j_xy[0]) / eps_j])
        det = float(np.linalg.det(J_mat))
        if det >= 0:
            continue
        cos_lat = math.cos(math.radians(mean_lat))
        m_per_px = float(math.sqrt(abs(det)) * cos_lat)
        if not (0.05 <= m_per_px <= 150.0):
            continue

        pred_ref = (H_px @ np.hstack([src_inl, np.ones((n_inl, 1))]).T).T
        pred_ref = pred_ref[:, :2] / pred_ref[:, 2:3]
        rmse_px = float(np.sqrt(np.mean(np.sum((pred_ref - ref_inl) ** 2, axis=1))))

        pred_3857 = (H_3857 @ np.hstack([src_inl, np.ones((n_inl, 1))]).T).T
        pred_3857 = pred_3857[:, :2] / pred_3857[:, 2:3]
        rmse_m = float(np.sqrt(np.mean(np.sum(((pred_3857 - dst_inl) * cos_lat) ** 2, axis=1))))
        holdout_m = _compute_holdout_rmse_m(src_inl, dst_inl, mean_lat, use_affine=prefer_affine)

        tps_model = None
        if n_inl >= 45 and rmse_m > 3.5 and holdout_m < 25.0:
            try:
                residuals = dst_inl - pred_3857
                tps_model = RBFInterpolator(src_inl, residuals, kernel="thin_plate_spline", smoothing=float(n_inl) * 18.0)
            except Exception:
                tps_model = None

        cand = GeorefTransform(
            method="affine_mercator" if prefer_affine else ("homography_tps" if tps_model else "homography"),
            H_px_to_3857=H_3857,
            inlier_count=n_inl,
            total_matches=len(matches),
            rmse_px=round(rmse_px, 3),
            rmse_m=round(rmse_m, 3),
            holdout_rmse_m=round(holdout_m, 3),
            meters_per_px=round(m_per_px, 4),
            tps_model=tps_model,
            gcps_px=[(float(p[0]), float(p[1])) for p in src_inl[:200]],
            gcps_3857=[(float(p[0]), float(p[1])) for p in dst_inl[:200]],
            diagnostics={"mosaic_shape": [mw, mh], "query_dim": tdim, "use_edge_channel": use_edge_channel},
        )
        if best_local is None or cand.inlier_count > best_local.inlier_count:
            best_local = cand
        if best_local.inlier_count >= 75 and best_local.holdout_rmse_m <= 12.0:
            break

    return best_local


def _extract_water_parks_channels(bgr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Renderer-invariant cyan waterbody + green park masks (works across Google Maps, OSM, Esri)."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    b, _, r = cv2.split(bgr)
    water = (
        (hsv[:, :, 0] >= 88)
        & (hsv[:, :, 0] <= 118)
        & (hsv[:, :, 1] >= 40)
        & (hsv[:, :, 2] >= 165)
        & ((b.astype(np.int16) - r.astype(np.int16)) >= 24)
    ).astype(np.float32)
    parks = (
        (hsv[:, :, 0] >= 36)
        & (hsv[:, :, 0] <= 78)
        & (hsv[:, :, 1] >= 25)
        & (hsv[:, :, 2] >= 150)
    ).astype(np.float32)
    return water, parks


def _georef_roadmap_water_ecc(
    roi_bgr: np.ndarray,
    canvas: MapCanvas,
    search_bbox: tuple[float, float, float, float],
    mean_lat: float,
) -> GeorefTransform | None:
    """Renderer-invariant Tier 3 georeferencer for Google Maps / OSM / Carto road-backed maps.

    Step 1: Multi-scale Water + Parks Normalized Cross-Correlation on OSM z12 (global coarse lock).
    Step 2: Sub-pixel Affine ECC refinement (cv2.findTransformECC) on OSM z13/z14 water + road edges.
    """
    m_coarse, b_coarse = fetch_tile_mosaic(search_bbox, zoom=12, provider="osm_carto", max_tiles=90)
    w_map, p_map = _extract_water_parks_channels(roi_bgr)
    w_ref, p_ref = _extract_water_parks_channels(m_coarse)

    use_water = (w_map.sum() > 2500) and (w_ref.sum() > 500)
    if not use_water and p_map.sum() < 5000:
        return None

    w_ref_s = cv2.GaussianBlur(w_ref, (5, 5), 0)
    p_ref_s = cv2.GaussianBlur(p_ref, (7, 7), 0)

    # Dynamic scale search range based on canvas vs reference mosaic width
    rh, rw = roi_bgr.shape[:2]
    mh, mw = m_coarse.shape[:2]
    min_sc = max(0.12, (mw * 0.18) / float(rw))
    max_sc = min(0.95, (mw * 0.96) / float(rw), (mh * 0.96) / float(rh))
    if max_sc <= min_sc:
        return None

    best_val, best_cfg = -1.0, None
    for sc in np.linspace(min_sc, max_sc, 60):
        tw, th = int(rw * sc), int(rh * sc)
        if tw >= mw or th >= mh or tw < 80 or th < 80:
            continue
        score_map = None
        if use_water:
            wt = cv2.GaussianBlur(cv2.resize(w_map, (tw, th), interpolation=cv2.INTER_AREA), (5, 5), 0)
            r_w = cv2.matchTemplate(w_ref_s, wt, cv2.TM_CCOEFF_NORMED)
            score_map = r_w * 0.72
        if p_map.sum() > 5000 and p_ref.sum() > 1500:
            pt = cv2.GaussianBlur(cv2.resize(p_map, (tw, th), interpolation=cv2.INTER_AREA), (7, 7), 0)
            r_p = cv2.matchTemplate(p_ref_s, pt, cv2.TM_CCOEFF_NORMED)
            score_map = r_p if score_map is None else (score_map + 0.28 * r_p)
        if score_map is None:
            continue
        _, mv, _, ml = cv2.minMaxLoc(score_map)
        if mv > best_val:
            best_val = float(mv)
            best_cfg = (float(sc), float(ml[0]), float(ml[1]))

    if best_cfg is None or best_val < 0.28:
        return None

    sc_c, ox_c, oy_c = best_cfg
    M_c = _mosaic_px_to_3857_matrix(mw, mh, b_coarse)
    H_px_c = np.array([[sc_c, 0.0, ox_c - canvas.x0 * sc_c], [0.0, sc_c, oy_c - canvas.y0 * sc_c], [0.0, 0.0, 1.0]], dtype=np.float64)
    H_3857 = M_c @ H_px_c

    # Step 2: Fine Sub-Pixel ECC Refinement on OSM z13/z14 cropped strictly to the locked canvas extent!
    corners_px = np.array([
        [canvas.x0, canvas.y0, 1.0],
        [canvas.x1, canvas.y0, 1.0],
        [canvas.x1, canvas.y1, 1.0],
        [canvas.x0, canvas.y1, 1.0],
    ], dtype=np.float64)
    c3857 = (H_3857 @ corners_px.T).T
    lons, lats = _TO_4326.transform(c3857[:, 0], c3857[:, 1])
    pad_lon = (float(lons.max()) - float(lons.min())) * 0.08
    pad_lat = (float(lats.max()) - float(lats.min())) * 0.08
    fine_bbox = (float(lons.min()) - pad_lon, float(lats.min()) - pad_lat, float(lons.max()) + pad_lon, float(lats.max()) + pad_lat)

    ecc_cc = best_val
    fine_method = "road_water_ncc_z12"
    try:
        m_fine, b_fine = fetch_tile_mosaic(fine_bbox, zoom=13, provider="osm_carto", max_tiles=90)
        fmh, fmw = m_fine.shape[:2]
        M_f = _mosaic_px_to_3857_matrix(fmw, fmh, b_fine)
        M_f_inv = np.linalg.inv(M_f)
        # Initial map-canvas -> fine-mosaic affine matrix
        H_init = M_f_inv @ H_3857
        # Convert full-image coords to roi_bgr local coords (u_full = u_roi + x0)
        T_roi = np.array([[1.0, 0.0, float(canvas.x0)], [0.0, 1.0, float(canvas.y0)], [0.0, 0.0, 1.0]], dtype=np.float64)
        H_roi_to_fine = H_init @ T_roi

        # Build clean structural feature images (Water*0.7 + Major Road/Highway Edges*0.3) for ECC!
        wf_map, pf_map = _extract_water_parks_channels(roi_bgr)
        wf_ref, pf_ref = _extract_water_parks_channels(m_fine)

        # Mask out red ward lines from map before extracting road edges
        roi_nored = roi_bgr.copy()
        hsv_r = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)
        is_red = ((hsv_r[:, :, 0] <= 14) | (hsv_r[:, :, 0] >= 164)) & (hsv_r[:, :, 1] >= 80)
        roi_nored[is_red] = 245

        def _road_edge_chan(bgr: np.ndarray) -> np.ndarray:
            hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
            # Yellow/orange/gold national & arterial highways are vivid in BOTH Google Maps and OSM!
            hwy = ((hsv[:, :, 0] >= 14) & (hsv[:, :, 0] <= 36) & (hsv[:, :, 1] >= 65) & (hsv[:, :, 2] >= 175)).astype(np.float32)
            return cv2.GaussianBlur(hwy, (5, 5), 0)

        hwy_map = _road_edge_chan(roi_nored)
        hwy_ref = _road_edge_chan(m_fine)

        feat_map = cv2.GaussianBlur(0.65 * wf_map + 0.25 * hwy_map + 0.10 * pf_map, (5, 5), 0).astype(np.float32)
        feat_ref = cv2.GaussianBlur(0.65 * wf_ref + 0.25 * hwy_ref + 0.10 * pf_ref, (5, 5), 0).astype(np.float32)

        # Warp feat_map into fine-mosaic frame using coarse lock, then run sub-pixel ECC residual!
        warped_init = cv2.warpAffine(feat_map, H_roi_to_fine[:2, :], (fmw, fmh), flags=cv2.INTER_LINEAR)
        warp_delta = np.eye(2, 3, dtype=np.float32)
        criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 120, 1e-5)
        cc, warp_delta = cv2.findTransformECC(
            feat_ref, warped_init, warp_delta, cv2.MOTION_AFFINE, criteria, None, 5
        )
        if cc > 0.35:
            # Note: cv2.findTransformECC maps template(feat_ref) -> input(warped_init) when WARP_INVERSE_MAP is used by warpAffine;
            # Specifically, warpAffine(warped_init, warp_delta, ..., WARP_INVERSE_MAP) aligns warped_init onto feat_ref!
            # So forward matrix from warped_init -> feat_ref is inv(warp_delta_3x3)!
            W_inv = np.vstack([warp_delta.astype(np.float64), [0.0, 0.0, 1.0]])
            W_fwd = np.linalg.inv(W_inv)
            H_roi_refined = W_fwd @ H_roi_to_fine
            H_full_refined = H_roi_refined @ np.linalg.inv(T_roi)
            H_3857 = M_f @ H_full_refined
            ecc_cc = float(cc)
            fine_method = "road_water_hwy_ecc_z13"
    except Exception:
        pass

    cos_lat = math.cos(math.radians(mean_lat))
    det = float(np.linalg.det(H_3857[:2, :2]))
    if det >= 0:
        return None
    m_per_px = float(math.sqrt(abs(det)) * cos_lat)
    # Estimate equivalent meter uncertainty from ECC correlation quality (high cc > 0.7 => ~4-8m on z13)
    est_rmse_m = max(2.5, (1.0 - min(0.95, ecc_cc)) * 24.0)

    return GeorefTransform(
        method=fine_method,
        H_px_to_3857=H_3857,
        inlier_count=int(round(ecc_cc * 100)),
        total_matches=100,
        rmse_px=round(est_rmse_m / max(0.5, m_per_px), 3),
        rmse_m=round(est_rmse_m, 3),
        holdout_rmse_m=round(est_rmse_m, 3),
        meters_per_px=round(m_per_px, 4),
        diagnostics={"coarse_ncc": round(best_val, 4), "fine_ecc_cc": round(ecc_cc, 4)},
    )


def georeference_map(
    intake: IntakeResult,
    chrome_mask: np.ndarray,
    city_bbox_lonlat: tuple[float, float, float, float],
    is_zoomed_single_ward: bool = False,
) -> GeorefTransform:
    """Stage 2 orchestrator: executes the 4-tier zero-click georeferencing cascade."""
    if intake.archetype == "A1_GEOPDF" and intake.geopdf_gpts:
        return _georef_geopdf(intake)

    assert intake.image_bgr is not None and intake.canvas is not None
    canvas = intake.canvas
    roi_bgr = intake.image_bgr[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
    roi_valid = chrome_mask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
    roi_clean_mask = _mask_out_red_overlays(roi_bgr, roi_valid)
    roi_gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)

    min_lon, min_lat, max_lon, max_lat = city_bbox_lonlat
    mean_lat = 0.5 * (min_lat + max_lat)

    # Expand city bbox slightly by 18% for safety margins around municipal edges
    dlon = (max_lon - min_lon) * 0.18
    dlat = (max_lat - min_lat) * 0.18
    search_bbox = (min_lon - dlon, min_lat - dlat, max_lon + dlon, max_lat + dlat)

    best_tf: GeorefTransform | None = None

    if intake.archetype == "A3_SAT_RASTER":
        # Tier 2: Satellite-to-Satellite coarse-to-fine registration (Esri World Imagery)
        # Escalate automatically from z15 -> z16 (tight inner-city wards) -> z14 (large citywide maps)
        zoom_cascade = (15, 16, 14) if is_zoomed_single_ward else (14, 15, 13)
        tf_coarse = None
        for cz in zoom_cascade:
            mosaic_c, bounds_c = fetch_tile_mosaic(search_bbox, zoom=cz, provider="esri_sat", max_tiles=260)
            cand = _match_against_mosaic(
                roi_gray, roi_clean_mask, canvas, mosaic_c, bounds_c, mean_lat,
                prefer_affine=False, nfeatures_map=7500, nfeatures_ref=22000, use_edge_channel=False,
            )
            if cand is not None and (tf_coarse is None or cand.inlier_count > tf_coarse.inlier_count):
                tf_coarse = cand
                tf_coarse.method = f"sat_coarse_z{cz}_{cand.method}"
            if tf_coarse is not None and tf_coarse.inlier_count >= 35:
                break

        if tf_coarse is not None:
            best_tf = tf_coarse

            # Fine refinement pass: project map canvas corners through coarse transform -> fetch z17 tiles!
            corners_px = np.array([
                [canvas.x0, canvas.y0],
                [canvas.x1, canvas.y0],
                [canvas.x1, canvas.y1],
                [canvas.x0, canvas.y1],
            ], dtype=np.float64)
            corners_ll = project_points_px_to_wgs84(corners_px, tf_coarse)
            f_min_lon, f_max_lon = float(corners_ll[:, 0].min()), float(corners_ll[:, 0].max())
            f_min_lat, f_max_lat = float(corners_ll[:, 1].min()), float(corners_ll[:, 1].max())
            pad_lon = max(0.002, (f_max_lon - f_min_lon) * 0.10)
            pad_lat = max(0.002, (f_max_lat - f_min_lat) * 0.10)
            fine_bbox = (f_min_lon - pad_lon, f_min_lat - pad_lat, f_max_lon + pad_lon, f_max_lat + pad_lat)

            fine_zoom = 17 if is_zoomed_single_ward else 15
            mosaic_f, bounds_f = fetch_tile_mosaic(fine_bbox, zoom=fine_zoom, provider="esri_sat", max_tiles=110)
            tf_fine = _match_against_mosaic(
                roi_gray, roi_clean_mask, canvas, mosaic_f, bounds_f, mean_lat,
                prefer_affine=False, nfeatures_map=10000, nfeatures_ref=20000, use_edge_channel=False,
            )
            if tf_fine is not None and tf_fine.inlier_count >= 18 and tf_fine.holdout_rmse_m <= tf_coarse.holdout_rmse_m * 1.15:
                best_tf = tf_fine
                best_tf.method = f"sat_fine_z{fine_zoom}_{tf_fine.method}"

    else:
        # Tier 3: Road / Cartographic map registration (e.g. Pune Google Maps PDF, DP sheets)
        # First try renderer-invariant Water + Parks + Highway NCC + Sub-Pixel ECC (works Google Maps <-> OSM!)
        tf_ecc = _georef_roadmap_water_ecc(roi_bgr, canvas, search_bbox, mean_lat)
        if tf_ecc is not None:
            best_tf = tf_ecc

        # Also attempt RootSIFT structure matching (strong on OSM-to-OSM or Esri-to-Esri road maps)
        if best_tf is None or best_tf.holdout_rmse_m > 10.0:
            for provider, z_try, edge_mode in [
                ("carto_voyager", 13, True),
                ("esri_street", 13, True),
                ("osm_carto", 13, True),
            ]:
                mosaic, bounds = fetch_tile_mosaic(search_bbox, zoom=z_try, provider=provider, max_tiles=120)
                tf = _match_against_mosaic(
                    roi_gray, roi_clean_mask, canvas, mosaic, bounds, mean_lat,
                    prefer_affine=True, nfeatures_map=10000, nfeatures_ref=20000, use_edge_channel=edge_mode,
                )
                if tf is not None:
                    tf.method = f"road_{provider}_z{z_try}_{tf.method}"
                    if best_tf is None or (tf.inlier_count >= 30 and tf.holdout_rmse_m < best_tf.holdout_rmse_m):
                        best_tf = tf
                    if best_tf.inlier_count >= 45 and best_tf.holdout_rmse_m <= 8.0:
                        break

    if best_tf is None:
        raise RuntimeError(
            f"Zero-click georeferencing failed for {intake.source_path.name} ({intake.archetype}) "
            f"within bbox {city_bbox_lonlat}. Escalate to RoMa GPU worker or Micro-QA."
        )

    return best_tf
