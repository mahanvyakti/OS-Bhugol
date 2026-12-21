"""Stage 3: Topology-First Planar Boundary Extraction & Multi-Map Consensus Fusion.

Treats every municipal ward map as a planar subdivision (DCEL) defined by thin boundary arcs,
preventing slivers, overlaps, and gaps from first principles.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import networkx as nx
import numpy as np
from shapely.geometry import LineString, MultiLineString, Polygon, MultiPolygon, Point
from shapely.ops import linemerge, polygonize, unary_union
from shapely.validation import make_valid
from skimage.morphology import skeletonize

from .config import MapCanvas


@dataclass
class PixelPolygonSet:
    """Extracted planar ward polygons in full-image pixel coordinates (u, v)."""
    polygons: list[Polygon]
    outer_boundary: Polygon | MultiPolygon | None
    ward_label_blobs: list[tuple[float, float, tuple[int, int, int, int]]] = field(default_factory=list)
    method: str = "lab_skeleton_polygonize"
    diagnostics: dict[str, Any] = field(default_factory=dict)


def extract_boundary_color_mask(
    image_bgr: np.ndarray,
    canvas: MapCanvas,
    chrome_mask: np.ndarray,
    target_color: str = "auto_red",
    custom_lab_center: tuple[float, float, float] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Isolate vivid ward boundary strokes (e.g., red/magenta/cyan/yellow) from base map.

    Returns:
        boundary_mask: uint8 (0/255) cleaned continuous boundary strokes (labels removed).
        label_mask: uint8 (0/255) disconnected small high-chroma blobs (likely ward numbers).
    """
    h, w = image_bgr.shape[:2]
    roi = image_bgr[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
    cm = chrome_mask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1] > 0

    b, g, r = cv2.split(roi)
    r_i = r.astype(np.int16)
    g_i = g.astype(np.int16)
    b_i = b.astype(np.int16)
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

    if custom_lab_center is not None:
        lab = cv2.cvtColor(roi, cv2.COLOR_BGR2LAB).astype(np.float32)
        dist = np.sqrt(
            (lab[:, :, 1] - custom_lab_center[1]) ** 2 + (lab[:, :, 2] - custom_lab_center[2]) ** 2
        )
        raw = ((dist < 24.0) & (hsv[:, :, 1] > 80) & cm).astype(np.uint8) * 255
    elif target_color == "auto_red":
        # Vivid red / crimson ward boundaries used across SEC Maharashtra (Pune, Parbhani, PCMC, NMC, etc.)
        # Strictly rejects orange highways, pink labels, and warm terrain roofs
        is_red_hue = (hsv[:, :, 0] <= 12) | (hsv[:, :, 0] >= 166)
        red_excess = (r_i - np.maximum(g_i, b_i))
        raw = (
            is_red_hue
            & (hsv[:, :, 1] >= 90)
            & (hsv[:, :, 2] >= 80)
            & (red_excess >= 42)
            & cm
        ).astype(np.uint8) * 255
    elif target_color == "auto_red_sat":
        # Thin anti-aliased red strokes on dark satellite imagery (e.g. Google Earth exports)
        is_red_hue = (hsv[:, :, 0] <= 14) | (hsv[:, :, 0] >= 164)
        red_excess = (r_i - np.maximum(g_i, b_i))
        raw = (
            is_red_hue
            & (hsv[:, :, 1] >= 72)
            & (hsv[:, :, 2] >= 65)
            & (red_excess >= 30)
            & cm
        ).astype(np.uint8) * 255
    elif target_color == "auto_magenta":
        is_mag = (hsv[:, :, 0] >= 135) & (hsv[:, :, 0] <= 170)
        raw = (is_mag & (hsv[:, :, 1] >= 90) & (hsv[:, :, 2] >= 80) & cm).astype(np.uint8) * 255
    elif target_color == "auto_blue":
        is_blue = (hsv[:, :, 0] >= 98) & (hsv[:, :, 0] <= 132)
        raw = (is_blue & (hsv[:, :, 1] >= 110) & (hsv[:, :, 2] >= 75) & cm).astype(np.uint8) * 255
    elif target_color == "auto_black":
        # Dark crisp boundary lines on light cartographic maps
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        raw = ((gray < 65) & (hsv[:, :, 1] < 45) & cm).astype(np.uint8) * 255
    else:
        # Automatic highest-chroma line color discovery in CIELAB
        lab = cv2.cvtColor(roi, cv2.COLOR_BGR2LAB).astype(np.float32)
        chroma = np.sqrt((lab[:, :, 1] - 128.0) ** 2 + (lab[:, :, 2] - 128.0) ** 2)
        raw = ((chroma > 42.0) & (hsv[:, :, 1] >= 100) & cm).astype(np.uint8) * 255

    # Separate connected components: long connected line network vs small ward-number digits / POI pins
    # Light 3x3 close first to fuse anti-aliased 1-2px breaks inside strokes
    closed_small = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    num_lbl, labels, stats, centroids = cv2.connectedComponentsWithStats(closed_small, connectivity=8)

    # Compute adaptive size threshold for boundary network vs isolated text/pins
    canvas_diag = float(np.hypot(canvas.width, canvas.height))
    min_line_span = max(35.0, canvas_diag * 0.018)

    line_roi = np.zeros_like(raw)
    label_roi = np.zeros_like(raw)
    for lbl in range(1, num_lbl):
        rx, ry, rw, rh, area = stats[lbl]
        span = float(np.hypot(rw, rh))
        # Boundary lines have large bounding span (even if thin!)
        if span >= min_line_span and area >= 40:
            line_roi[labels == lbl] = 255
        elif 18 <= area <= 4500 and 6 <= max(rw, rh) <= int(canvas_diag * 0.045):
            # Likely a ward number digit or small symbol
            label_roi[labels == lbl] = 255

    boundary_full = np.zeros((h, w), dtype=np.uint8)
    label_full = np.zeros((h, w), dtype=np.uint8)
    boundary_full[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1] = line_roi
    label_full[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1] = label_roi
    return boundary_full, label_full


def _bridge_oriented_gaps(skel: np.ndarray, max_gap_px: int = 28, max_angle_deg: float = 35.0) -> np.ndarray:
    """Reconnect small breaks in a 1-pixel boundary skeleton caused by overlapping labels/icons.

    Uses endpoint tangent estimation + oriented alignment so lines bridge straight across text
    without creating false cross-ward shortcuts.
    """
    ys, xs = np.where(skel > 0)
    if len(xs) < 20:
        return skel

    # 8-neighbor count per skeleton pixel
    kernel = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], dtype=np.uint8)
    skel_bin = (skel > 0).astype(np.uint8)
    nb_count = cv2.filter2D(skel_bin, -1, kernel) * skel_bin

    ep_y, ep_x = np.where((skel_bin > 0) & (nb_count == 1))
    if len(ep_x) < 2:
        return skel

    # Trace short 6-pixel tail from each endpoint to compute outward tangent vector
    endpoints: list[tuple[int, int, np.ndarray]] = []
    h, w = skel.shape
    for x0, y0 in zip(ep_x, ep_y):
        cx, cy = int(x0), int(y0)
        visited = {(cx, cy)}
        for _ in range(7):
            found = False
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    nx_, ny_ = cx + dx, cy + dy
                    if 0 <= nx_ < w and 0 <= ny_ < h and skel_bin[ny_, nx_] and (nx_, ny_) not in visited:
                        visited.add((nx_, ny_))
                        cx, cy = nx_, ny_
                        found = True
                        break
                if found:
                    break
            if not found:
                break
        vec = np.array([x0 - cx, y0 - cy], dtype=np.float64)
        norm = np.linalg.norm(vec)
        if norm > 0.5:
            vec /= norm
            endpoints.append((int(x0), int(y0), vec))

    out = skel.copy()
    cos_thresh = np.cos(np.radians(max_angle_deg))
    used: set[int] = set()

    # Pair endpoints greedily by best distance + tangent collinearity score
    candidates: list[tuple[float, int, int]] = []
    for i in range(len(endpoints)):
        x1, y1, v1 = endpoints[i]
        for j in range(i + 1, len(endpoints)):
            x2, y2, v2 = endpoints[j]
            dx, dy = x2 - x1, y2 - y1
            dist = float(np.hypot(dx, dy))
            if dist < 2.0 or dist > max_gap_px:
                continue
            d_hat = np.array([dx / dist, dy / dist])
            # v1 should point toward p2; v2 should point toward p1
            align1 = float(np.dot(v1, d_hat))
            align2 = float(np.dot(v2, -d_hat))
            if align1 >= cos_thresh and align2 >= cos_thresh:
                score = dist * (2.2 - 0.5 * (align1 + align2))
                candidates.append((score, i, j))

    candidates.sort(key=lambda t: t[0])
    for _, i, j in candidates:
        if i in used or j in used:
            continue
        x1, y1, _ = endpoints[i]
        x2, y2, _ = endpoints[j]
        cv2.line(out, (x1, y1), (x2, y2), 255, 1)
        used.add(i)
        used.add(j)

    # Also snap remaining single endpoints very close (< 12px) to an existing T-junction line
    skel_bin2 = (out > 0).astype(np.uint8)
    for idx, (x1, y1, v1) in enumerate(endpoints):
        if idx in used:
            continue
        for step in range(2, min(14, max_gap_px)):
            tx = int(round(x1 + v1[0] * step))
            ty = int(round(y1 + v1[1] * step))
            if not (0 <= tx < w and 0 <= ty < h):
                break
            if skel_bin2[ty, tx] > 0:
                cv2.line(out, (x1, y1), (tx, ty), 255, 1)
                break

    return out


def _prune_spurs(skel: np.ndarray, min_spur_len: int = 18) -> np.ndarray:
    """Iteratively remove short dangling branches from a 1-pixel skeleton."""
    skel_bin = (skel > 0).astype(np.uint8)
    kernel = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], dtype=np.uint8)
    for _ in range(min_spur_len):
        nb = cv2.filter2D(skel_bin, -1, kernel) * skel_bin
        tips = (skel_bin > 0) & (nb <= 1)
        if not np.any(tips):
            break
        skel_bin[tips] = 0
    return (skel_bin * 255).astype(np.uint8)


def skeleton_to_planar_polygons(
    boundary_mask: np.ndarray,
    canvas: MapCanvas,
    min_ward_area_frac: float = 0.0012,
    max_ward_area_frac: float = 0.72,
    simplify_px: float = 1.2,
    gap_bridge_px: int = 28,
) -> PixelPolygonSet:
    """Convert a raster boundary stroke mask into watertight, shared-edge planar polygons.

    Uses connected-component interior flood-fill + exact shared boundary graph tracing so adjacent
    polygons share identical vertices along common edges with zero sliver gaps.
    """
    roi = boundary_mask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
    rh, rw = roi.shape
    canvas_area = float(rh * rw)

    # Step 1: Close small anti-aliased holes & extract 1-px medial skeleton
    closed = cv2.morphologyEx(roi, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    skel = (skeletonize(closed > 0).astype(np.uint8)) * 255

    # Step 2: Oriented gap bridging across text/icon breaks + spur pruning
    skel = _bridge_oriented_gaps(skel, max_gap_px=gap_bridge_px)
    # Re-skeletonize cleanly after bridging lines
    skel = (skeletonize(skel > 0).astype(np.uint8)) * 255
    skel = _prune_spurs(skel, min_spur_len=16)

    # Step 3: Build topological pixel graph from 1-px skeleton -> extract exact LineStrings between junctions
    # Using 8-connectivity with junction detection yields exact shared arcs for shapely.ops.polygonize!
    skel_bin = (skel > 0).astype(np.uint8)
    # Dilate by 1px to guarantee 4-connected barrier when checking enclosed faces,
    # while tracing exact skeleton arcs directly into NetworkX for planar polygonization.
    ys, xs = np.where(skel_bin > 0)
    if len(xs) < 30:
        return PixelPolygonSet(polygons=[], outer_boundary=None, diagnostics={"reason": "too_few_skeleton_pixels"})

    # Fast graph construction on skeleton pixels
    G = nx.Graph()
    coords_set = set(zip(xs.tolist(), ys.tolist()))
    for x, y in coords_set:
        # Add 4-neighbors first, then diagonal only if no orthogonal shortcut creates tiny 1px triangles
        has_orth = []
        for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            nb = (x + dx, y + dy)
            if nb in coords_set:
                G.add_edge((x, y), nb)
                has_orth.append((dx, dy))
        for dx, dy in ((1, 1), (1, -1)):
            nb = (x + dx, y + dy)
            if nb in coords_set:
                # Skip diagonal if both orthogonal corners are also present (avoids tiny 0.5px micro-triangles)
                if not ((x + dx, y) in coords_set or (x, y + dy) in coords_set):
                    G.add_edge((x, y), nb)

    # Remove tiny isolated connected graph components
    for comp in list(nx.connected_components(G)):
        if len(comp) < 25:
            G.remove_nodes_from(comp)

    # Contract degree-2 chains into clean arcs between degree != 2 junction nodes
    junctions = {n for n, d in G.degree() if d != 2}
    arcs: list[LineString] = []
    visited_edges: set[tuple[tuple[int, int], tuple[int, int]]] = set()

    def _edge_key(a, b):
        return (a, b) if a <= b else (b, a)

    # Trace arcs starting from every junction
    for jnode in junctions:
        for nbr in list(G.neighbors(jnode)):
            ek = _edge_key(jnode, nbr)
            if ek in visited_edges:
                continue
            chain = [jnode, nbr]
            visited_edges.add(ek)
            prev, curr = jnode, nbr
            while curr not in junctions:
                nbrs = [n for n in G.neighbors(curr) if n != prev]
                if not nbrs:
                    break
                nxt = nbrs[0]
                ek2 = _edge_key(curr, nxt)
                if ek2 in visited_edges:
                    break
                visited_edges.add(ek2)
                chain.append(nxt)
                prev, curr = curr, nxt
            if len(chain) >= 2:
                ls = LineString([(p[0] + canvas.x0, p[1] + canvas.y0) for p in chain])
                if simplify_px > 0 and len(chain) > 3:
                    ls = ls.simplify(simplify_px, preserve_topology=True)
                arcs.append(ls)

    # Also trace pure closed loops (zero junctions — e.g. single isolated ward map like Parbhani Ward 01!)
    for u, v in G.edges():
        ek = _edge_key(u, v)
        if ek in visited_edges:
            continue
        chain = [u, v]
        visited_edges.add(ek)
        prev, curr = u, v
        while True:
            nbrs = [n for n in G.neighbors(curr) if n != prev]
            if not nbrs:
                break
            nxt = nbrs[0]
            ek2 = _edge_key(curr, nxt)
            if ek2 in visited_edges:
                if nxt == chain[0]:
                    chain.append(nxt)
                break
            visited_edges.add(ek2)
            chain.append(nxt)
            prev, curr = curr, nxt
        if len(chain) >= 4:
            ls = LineString([(p[0] + canvas.x0, p[1] + canvas.y0) for p in chain])
            if simplify_px > 0:
                ls = ls.simplify(simplify_px, preserve_topology=True)
            arcs.append(ls)

    # Planar polygonize — GUARANTEES watertight shared edges!
    raw_polys = list(polygonize(arcs))

    min_area = canvas_area * min_ward_area_frac
    max_area = canvas_area * max_ward_area_frac

    # Filter out micro-artifacts (e.g. tiny double-line loops) and full-canvas exterior frames
    valid_polys: list[Polygon] = []
    for poly in raw_polys:
        p = make_valid(poly)
        if p.geom_type == "MultiPolygon":
            parts = list(p.geoms)
        elif p.geom_type == "Polygon":
            parts = [p]
        else:
            continue
        for part in parts:
            if min_area <= part.area <= max_area:
                valid_polys.append(part)

    # Remove parent/container polygons if a polygon completely contains >= 2 child polygons
    # (prevents outer MC boundary loop from duplicating interior wards)
    final_polys: list[Polygon] = []
    for i, p in enumerate(valid_polys):
        contained_children = 0
        for j, q in enumerate(valid_polys):
            if i == j:
                continue
            if p.area > q.area * 1.3 and p.contains(q.representative_point()):
                contained_children += 1
        if contained_children < 2:
            final_polys.append(p)

    # Sort deterministically (top-to-bottom, left-to-right)
    final_polys.sort(key=lambda g: (round(g.centroid.y / 80.0), g.centroid.x))
    outer = unary_union(final_polys) if final_polys else None

    return PixelPolygonSet(
        polygons=final_polys,
        outer_boundary=outer,
        method="lab_skeleton_polygonize",
        diagnostics={
            "skeleton_pixels": int(len(xs)),
            "graph_junctions": len(junctions),
            "arcs": len(arcs),
            "raw_polygons": len(raw_polys),
            "filtered_polygons": len(final_polys),
        },
    )


def extract_single_ward_polygon(
    image_bgr: np.ndarray,
    canvas: MapCanvas,
    chrome_mask: np.ndarray,
    target_color: str = "auto_red_sat",
) -> PixelPolygonSet:
    """Specialized high-recall extractor for single-ward maps (e.g. Parbhani Ward 01..16 JPGs).

    Extracts the dominant closed ward loop WITHOUT eroding open endpoints before gap closure,
    and avoids masking out red boundary pixels that touch white table margins.
    """
    # For boundary stroke extraction on single-ward satellite maps, do NOT mask red strokes near table borders
    # (only keep full canvas box; red text inside tables is tiny and filtered out by span!)
    full_canvas_mask = np.zeros(image_bgr.shape[:2], dtype=np.uint8)
    full_canvas_mask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1] = 255

    bmask, _ = extract_boundary_color_mask(image_bgr, canvas, full_canvas_mask, target_color=target_color)
    roi = bmask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1]
    rh, rw = roi.shape
    canvas_area = float(rh * rw)

    # Reject any red pixels strictly inside the right-side/bottom white tables (where red totals appear)
    # by shrinking chrome_mask exclusion inward by 12px so boundary strokes right on the table edge survive!
    inv_chrome = (chrome_mask[canvas.y0 : canvas.y1, canvas.x0 : canvas.x1] == 0).astype(np.uint8)
    deep_table = cv2.erode(inv_chrome, np.ones((19, 19), np.uint8))
    roi[deep_table > 0] = 0

    # Gently close small 1-6px anti-aliased / icon breaks
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    fused = cv2.morphologyEx(roi, cv2.MORPH_CLOSE, k_close)

    # Keep only significant boundary components (reject tiny text/pins)
    n_lbl, lbls, stats, _ = cv2.connectedComponentsWithStats(fused, connectivity=8)
    comp_spans = []
    for lbl in range(1, n_lbl):
        span = float(np.hypot(stats[lbl, cv2.CC_STAT_WIDTH], stats[lbl, cv2.CC_STAT_HEIGHT]))
        if span >= 55.0 and stats[lbl, cv2.CC_STAT_AREA] >= 75:
            comp_spans.append((stats[lbl, cv2.CC_STAT_AREA], lbl))
    comp_spans.sort(reverse=True)
    clean_roi = np.zeros_like(fused)
    for _, lbl in comp_spans[:6]:
        clean_roi[lbls == lbl] = 255

    # Step 1: Fast exterior flood-fill check! If the red loop is already closed (or closed with 9x9 dilate),
    # inverting the exterior flood fill immediately yields the exact ward interior mask!
    for dil_sz in (3, 7, 13):
        barrier = cv2.dilate(clean_roi, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dil_sz, dil_sz)))
        padded = cv2.copyMakeBorder(barrier, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=0)
        ff = padded.copy()
        flood_mask = np.zeros((rh + 6, rw + 6), dtype=np.uint8)
        cv2.floodFill(ff, flood_mask, (0, 0), 128)
        interior = ((ff[2:-2, 2:-2] == 0)).astype(np.uint8) * 255
        n_int, int_lbls, int_stats, _ = cv2.connectedComponentsWithStats(interior, connectivity=4)
        best_lbl, best_area = -1, 0
        for lbl in range(1, n_int):
            a = int(int_stats[lbl, cv2.CC_STAT_AREA])
            if canvas_area * 0.018 <= a <= canvas_area * 0.85 and a > best_area:
                best_area = a
                best_lbl = lbl
        if best_lbl > 0:
            # Recover exact centerline by expanding interior by half of dil_sz
            ward_mask = (int_lbls == best_lbl).astype(np.uint8) * 255
            if dil_sz > 3:
                ward_mask = cv2.dilate(ward_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dil_sz // 2, dil_sz // 2)))
            contours, _ = cv2.findContours(ward_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            if contours:
                c_max = max(contours, key=cv2.contourArea)
                pts = [(float(p[0][0] + canvas.x0), float(p[0][1] + canvas.y0)) for p in c_max]
                if len(pts) >= 4:
                    pts.append(pts[0])
                    poly = make_valid(Polygon(pts)).simplify(1.2, preserve_topology=True)
                    if poly.geom_type == "MultiPolygon":
                        poly = max(poly.geoms, key=lambda g: g.area)
                    if poly.geom_type == "Polygon" and poly.area >= canvas_area * 0.018:
                        return PixelPolygonSet(
                            polygons=[poly],
                            outer_boundary=poly,
                            method=f"single_ward_floodfill_d{dil_sz}",
                            diagnostics={"area_px": round(poly.area, 1), "dil_sz": dil_sz},
                        )

    # Step 2: Topological Cycle-Closure Bridging!
    # Build pixel graph on the skeleton of major boundary strokes; connect endpoint pairs (e_i, e_j)
    # ONLY when they join separate components OR have graph path distance > 4x Euclidean distance!
    skel = (skeletonize(clean_roi > 0).astype(np.uint8)) * 255
    skel = _prune_spurs(skel, min_spur_len=5)
    skel_bin = (skel > 0).astype(np.uint8)

    # Remove tiny skeleton specks (< 35 px)
    ns_lbl, slbls, sstats, _ = cv2.connectedComponentsWithStats(skel_bin, connectivity=8)
    for lbl in range(1, ns_lbl):
        if sstats[lbl, cv2.CC_STAT_AREA] < 35:
            skel_bin[slbls == lbl] = 0

    ys_s, xs_s = np.where(skel_bin > 0)
    if len(xs_s) >= 40:
        G = nx.Graph()
        pset = set(zip(xs_s.tolist(), ys_s.tolist()))
        for x, y in pset:
            for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1)):
                nb = (x + dx, y + dy)
                if nb in pset:
                    G.add_edge((x, y), nb)

        # Iteratively bridge highest-priority topological gaps until a large ward cycle closes
        for _ in range(16):
            eps = [n for n, d in G.degree() if d == 1]
            if len(eps) < 2:
                break
            comp_id: dict[tuple[int, int], int] = {}
            for cid, comp in enumerate(nx.connected_components(G)):
                for node in comp:
                    comp_id[node] = cid

            best_d, best_pair = 1e9, None
            for i in range(len(eps)):
                p1 = eps[i]
                for j in range(i + 1, len(eps)):
                    p2 = eps[j]
                    d_euc = float(np.hypot(p1[0] - p2[0], p1[1] - p2[1]))
                    if d_euc < 2.0 or d_euc > 450.0 or d_euc >= best_d:
                        continue
                    if comp_id[p1] != comp_id[p2]:
                        best_d = d_euc
                        best_pair = (p1, p2)
                    else:
                        # Same component: check if bridging closes a genuine large loop (d_graph > 4 * d_euc)
                        try:
                            d_graph = nx.shortest_path_length(G, p1, p2)
                        except nx.NetworkXNoPath:
                            d_graph = 10**9
                        if d_graph > max(120, int(4.0 * d_euc)):
                            best_d = d_euc
                            best_pair = (p1, p2)
            if best_pair is None:
                break
            p1, p2 = best_pair
            cv2.line(skel_bin, p1, p2, 1, 1)
            G.add_edge(p1, p2)

            # Check immediately if a closed ward interior appeared!
            barrier = cv2.dilate((skel_bin * 255).astype(np.uint8), np.ones((3, 3), np.uint8))
            padded = cv2.copyMakeBorder(barrier, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=0)
            ff = padded.copy()
            cv2.floodFill(ff, np.zeros((rh + 6, rw + 6), dtype=np.uint8), (0, 0), 128)
            interior = (ff[2:-2, 2:-2] == 0).astype(np.uint8) * 255
            contours, _ = cv2.findContours(interior, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            if contours:
                c_max = max(contours, key=cv2.contourArea)
                if cv2.contourArea(c_max) >= canvas_area * 0.018:
                    pts = [(float(p[0][0] + canvas.x0), float(p[0][1] + canvas.y0)) for p in c_max]
                    pts.append(pts[0])
                    poly = make_valid(Polygon(pts)).simplify(1.2, preserve_topology=True)
                    if poly.geom_type == "MultiPolygon":
                        poly = max(poly.geoms, key=lambda g: g.area)
                    if poly.geom_type == "Polygon":
                        return PixelPolygonSet(
                            polygons=[poly],
                            outer_boundary=poly,
                            method="single_ward_topo_cycle_closed",
                            diagnostics={"area_px": round(poly.area, 1)},
                        )

    return PixelPolygonSet(polygons=[], outer_boundary=None, method="single_ward_failed")


def fuse_multi_ward_polygons_wgs84(
    ward_geoms: dict[int, Polygon],
    snap_tolerance_deg: float = 0.00022,  # ~24 meters
) -> dict[int, Polygon]:
    """Multi-Map Consensus Fusion: fuse independently digitized adjacent wards into a watertight partition.

    Eliminates overlaps and sliver gaps created when 16 separate individual ward maps (like Parbhani)
    are registered independently. Uses symmetric overlap bisection + interior gap healing.
    """
    if len(ward_geoms) <= 1:
        return ward_geoms

    from shapely.ops import snap

    ids = sorted(ward_geoms.keys())
    cleaned: dict[int, Polygon] = {}
    for wid in ids:
        g = make_valid(ward_geoms[wid])
        if g.geom_type == "MultiPolygon":
            g = max(g.geoms, key=lambda p: p.area)
        cleaned[wid] = g

    # Step 1: Resolve pairwise overlaps cleanly by bisecting the overlap region via centroid Voronoi split
    # (far fairer than arbitrary overwrite order!)
    for i_idx in range(len(ids)):
        wi = ids[i_idx]
        for j_idx in range(i_idx + 1, len(ids)):
            wj = ids[j_idx]
            gi, gj = cleaned[wi], cleaned[wj]
            if not gi.intersects(gj):
                continue
            ov = gi.intersection(gj)
            if ov.is_empty or ov.area <= 1e-12:
                continue
            # Split overlap along perpendicular bisector between the two ward centroids
            ci, cj = gi.centroid, gj.centroid
            # Assign overlap pixels closer to ci vs cj by shrinking each slightly from the other's exterior
            # Using symmetric half-difference + Voronoi-like buffer comparison
            di = gi.difference(gj)
            dj = gj.difference(gi)
            if di.is_empty or dj.is_empty:
                continue
            # Split overlap by buffering non-overlapping cores outward equally
            ov_half_i = ov.intersection(di.buffer(snap_tolerance_deg * 0.5))
            ov_half_j = ov.intersection(dj.buffer(snap_tolerance_deg * 0.5))
            only_i = ov_half_i.difference(ov_half_j)
            only_j = ov_half_j.difference(ov_half_i)
            rem = ov.difference(only_i).difference(only_j)
            # Assign remaining core of overlap to smaller ward (preserves narrow wards)
            if gi.area <= gj.area:
                gi_new = unary_union([di, only_i, rem])
                gj_new = unary_union([dj, only_j])
            else:
                gi_new = unary_union([di, only_i])
                gj_new = unary_union([dj, only_j, rem])

            for w_key, geom_new in ((wi, gi_new), (wj, gj_new)):
                geom_new = make_valid(geom_new)
                if geom_new.geom_type == "MultiPolygon":
                    geom_new = max(geom_new.geoms, key=lambda p: p.area)
                if geom_new.geom_type == "Polygon" and not geom_new.is_empty:
                    cleaned[w_key] = geom_new

    # Step 2: Close narrow interior sliver gaps (< ~25m wide) between adjacent wards
    union_all = unary_union(list(cleaned.values()))
    # Morphological close on the combined union finds interior slivers
    closed_union = union_all.buffer(snap_tolerance_deg * 0.6).buffer(-snap_tolerance_deg * 0.6)
    slivers = closed_union.difference(union_all)
    if not slivers.is_empty:
        sliver_parts = list(slivers.geoms) if slivers.geom_type in ("MultiPolygon", "GeometryCollection") else [slivers]
        for sp in sliver_parts:
            if sp.geom_type != "Polygon" or sp.area > 1e-6:
                continue
            # Attach tiny interior sliver to adjacent ward with longest shared boundary
            best_w = None
            best_len = 0.0
            for wid, g in cleaned.items():
                shared = g.boundary.intersection(sp.boundary).length
                if shared > best_len:
                    best_len = shared
                    best_w = wid
            if best_w is not None and best_len > 0:
                merged = make_valid(unary_union([cleaned[best_w], sp]))
                if merged.geom_type == "Polygon":
                    cleaned[best_w] = merged

    # Step 3: Vertex snapping + final exact zero-overlap guarantee
    for i_idx in range(len(ids)):
        wi = ids[i_idx]
        for j_idx in range(i_idx + 1, len(ids)):
            wj = ids[j_idx]
            if cleaned[wi].buffer(snap_tolerance_deg * 0.3).intersects(cleaned[wj]):
                snapped = make_valid(snap(cleaned[wj], cleaned[wi], snap_tolerance_deg * 0.25))
                if snapped.intersects(cleaned[wi]):
                    snapped = make_valid(snapped.difference(cleaned[wi]))
                if snapped.geom_type == "Polygon" and not snapped.is_empty:
                    cleaned[wj] = snapped
                elif snapped.geom_type == "MultiPolygon":
                    cleaned[wj] = max(snapped.geoms, key=lambda p: p.area)

    return cleaned
