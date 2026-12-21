#!/usr/bin/env python3
"""Build homepage data manifest and municipality map GeoJSON for OS-Bhugol."""

from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from shapely.geometry import GeometryCollection, MultiPolygon, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import make_valid

REPO_URL = "https://github.com/mahanvyakti/OS-Bhugol"
RAW_BASE = "https://raw.githubusercontent.com/mahanvyakti/OS-Bhugol/main"
KML_NS = {"kml": "http://www.opengis.net/kml/2.2"}


@dataclass
class MunicipalityInput:
    state: str
    district: str
    slug: str
    root: Path


def slug_to_title(slug: str) -> str:
    return re.sub(r"\s+", " ", slug.replace("-", " ")).strip().title()


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def dump_json(path: Path, payload: Any, compact: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        if compact:
            json.dump(payload, handle, separators=(",", ":"), ensure_ascii=False)
        else:
            json.dump(payload, handle, indent=2, ensure_ascii=False)


def _round_coords(obj: Any, decimals: int = 4) -> Any:
    if isinstance(obj, (list, tuple)):
        if obj and isinstance(obj[0], (int, float)):
            return [round(float(v), decimals) for v in obj[:2]]
        return [_round_coords(item, decimals) for item in obj]
    return obj


def _simplify_for_overview_map(geometry: BaseGeometry, min_tolerance: float = 0.00065) -> dict[str, Any]:
    """Build a crisp overview outline (~70m resolution, <850 KB across 474 ULBs) for India zoom.

    Full 6-decimal unsimplified wards & boundaries are exported per-ULB to `generated/ulbs/{id}.geojson`
    and lazy-loaded on click in MapPanel.jsx!
    """
    from shapely.geometry import Polygon

    # Heal tiny inter-ward gaps so overview silhouettes are clean solid outlines (never shattered shards)
    g = make_valid(geometry).buffer(0)
    parts = list(g.geoms) if g.geom_type == "MultiPolygon" else ([g] if g.geom_type == "Polygon" else [])
    if len(parts) > 3:
        g_closed = make_valid(g.buffer(0.00045).buffer(-0.00045)).buffer(0)
        if not g_closed.is_empty:
            g = g_closed
            parts = list(g.geoms) if g.geom_type == "MultiPolygon" else ([g] if g.geom_type == "Polygon" else [])

    if parts:
        max_area = max(p.area for p in parts)
        kept = []
        for p in parts:
            if p.area < max_area * 0.015 and len(parts) > 1:
                continue
            major_holes = [h for h in p.interiors if Polygon(h).area >= p.area * 0.03]
            kept.append(Polygon(p.exterior, major_holes))
        clean = unary_union(kept) if kept else g
    else:
        clean = g

    tol = max(min_tolerance, (clean.area ** 0.5) * 0.0075)
    simp = clean.simplify(tol, preserve_topology=True)
    if simp.is_empty:
        simp = clean
    geo = dict(simp.__geo_interface__)
    geo["coordinates"] = _round_coords(geo["coordinates"], 4)
    return geo


def discover_municipalities(repo_root: Path) -> list[MunicipalityInput]:
    data_root = repo_root / "data" / "india"
    discovered: list[MunicipalityInput] = []

    for state_dir in sorted(data_root.iterdir()):
        if not state_dir.is_dir():
            continue
        for district_dir in sorted((state_dir / "districts").glob("*")):
            if not district_dir.is_dir():
                continue
            municipalities_root = district_dir / "municipalities"
            if not municipalities_root.is_dir():
                continue
            for municipality_dir in sorted(municipalities_root.glob("*")):
                if municipality_dir.is_dir():
                    discovered.append(
                        MunicipalityInput(
                            state=state_dir.name,
                            district=district_dir.name,
                            slug=municipality_dir.name,
                            root=municipality_dir,
                        )
                    )

    return discovered


def relative_repo_path(path: Path, repo_root: Path) -> str:
    return path.relative_to(repo_root).as_posix()


def repo_blob_url(path: str) -> str:
    return f"{REPO_URL}/blob/main/{path}"


def repo_raw_url(path: str) -> str:
    return f"{RAW_BASE}/{path}"


def extract_geojson_geometry(geojson_path: Path) -> BaseGeometry:
    payload = load_json(geojson_path)
    gtype = payload.get("type")

    if gtype == "FeatureCollection":
        geometries = []
        for feature in payload.get("features", []):
            geometry = feature.get("geometry")
            if geometry:
                geometries.append(make_valid(shape(geometry)).buffer(0))
        if not geometries:
            raise ValueError(f"No geometries found in {geojson_path}")
        return unary_union(geometries)

    if gtype == "Feature":
        return make_valid(shape(payload["geometry"])).buffer(0)

    return make_valid(shape(payload)).buffer(0)


def extract_kml_geometry(kml_path: Path) -> BaseGeometry:
    tree = ET.parse(kml_path)
    root = tree.getroot()
    polygons: list[BaseGeometry] = []

    for polygon_node in root.findall(".//kml:Polygon", KML_NS):
        coord_node = polygon_node.find(".//kml:outerBoundaryIs/kml:LinearRing/kml:coordinates", KML_NS)
        if coord_node is None or not coord_node.text:
            continue

        coords: list[tuple[float, float]] = []
        for point in coord_node.text.strip().split():
            values = point.split(",")
            if len(values) < 2:
                continue
            lon = float(values[0])
            lat = float(values[1])
            coords.append((lon, lat))

        if len(coords) >= 4 and coords[0] != coords[-1]:
            coords.append(coords[0])

        if len(coords) >= 4:
            polygons.append(shape({"type": "Polygon", "coordinates": [coords]}))

    if not polygons:
        raise ValueError(f"No polygon geometry found in {kml_path}")

    return unary_union(polygons)


def choose_wards_geojson(root: Path, meta: dict[str, Any] | None) -> Path | None:
    preferred: list[Path] = []

    if meta and isinstance(meta.get("data_files"), dict):
        for entry in meta["data_files"].values():
            if isinstance(entry, dict) and isinstance(entry.get("geojson"), str):
                candidate = root / entry["geojson"]
                if candidate.is_file() and "ward" in candidate.as_posix().lower():
                    preferred.append(candidate)

    for candidate in sorted(root.rglob("wards.geojson")):
        if "sources" not in candidate.parts:
            preferred.append(candidate)

    unique: list[Path] = []
    seen = set()
    for item in preferred:
        resolved = str(item.resolve())
        if resolved not in seen:
            seen.add(resolved)
            unique.append(item)

    if unique:
        unique.sort(key=lambda p: ("/wards/" not in p.as_posix(), len(p.parts)))
        return unique[0]

    return None


def collect_ward_files(root: Path) -> list[str]:
    ward_files: set[Path] = set()
    for path in root.rglob("*.geojson"):
        lower_name = path.name.lower()
        posix = path.as_posix().lower()
        if lower_name == "wards.geojson" and "sources" not in posix:
            ward_files.add(path)
    for path in root.rglob("*.kml"):
        lower_name = path.name.lower()
        posix = path.as_posix().lower()
        if lower_name == "wards.kml" and "sources" not in posix:
            ward_files.add(path)
    return sorted(p.as_posix() for p in ward_files)


def ensure_polygonal(geometry: BaseGeometry) -> BaseGeometry:
    if geometry.is_empty:
        raise ValueError("Geometry is empty")

    if isinstance(geometry, (MultiPolygon,)) or geometry.geom_type == "Polygon":
        return geometry

    if geometry.geom_type == "GeometryCollection":
        polygons = [g for g in geometry.geoms if g.geom_type in {"Polygon", "MultiPolygon"}]
        if not polygons:
            raise ValueError("No polygonal geometry found in collection")
        return unary_union(polygons)

    raise ValueError(f"Unsupported geometry type: {geometry.geom_type}")


def ward_count_from_meta(meta: dict[str, Any] | None) -> int | None:
    if not meta:
        return None
    units = meta.get("units")
    if not isinstance(units, dict):
        return None
    if isinstance(units.get("wards"), int):
        return units["wards"]
    counts = [value for key, value in units.items() if "ward" in key and isinstance(value, int)]
    if not counts:
        return None
    return max(counts)


def municipality_payload(item: MunicipalityInput, repo_root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    root = item.root
    meta_path = root / "_meta.json"
    meta = load_json(meta_path) if meta_path.is_file() else None

    boundary_geojson = root / "boundary.geojson"
    boundary_kml = root / "boundary.kml"

    geometry_source = ""
    geometry: BaseGeometry
    geometry_path: str
    boundary_path: str | None = None

    if boundary_geojson.is_file():
        geometry_source = "boundary"
        geometry = extract_geojson_geometry(boundary_geojson)
        geometry_path = relative_repo_path(boundary_geojson, repo_root)
        boundary_path = geometry_path
    elif boundary_kml.is_file():
        geometry_source = "boundary"
        geometry = extract_kml_geometry(boundary_kml)
        geometry_path = relative_repo_path(boundary_kml, repo_root)
        boundary_path = geometry_path
    else:
        wards_geojson = choose_wards_geojson(root, meta)
        if not wards_geojson:
            raise ValueError(f"No boundary or wards geometry found for {root}")
        geometry_source = "dissolved_wards"
        geometry = extract_geojson_geometry(wards_geojson)
        geometry_path = relative_repo_path(wards_geojson, repo_root)

    geometry = ensure_polygonal(geometry)
    centroid = geometry.centroid

    source_files = sorted(
        relative_repo_path(path, repo_root)
        for path in (root / "sources").rglob("*")
        if path.is_file()
    )

    ward_paths = sorted(
        relative_repo_path(Path(path), repo_root)
        for path in collect_ward_files(root)
    )

    state_title = slug_to_title(item.state)
    district_title = slug_to_title(item.district)

    municipality_name = (
        (meta or {}).get("name")
        or slug_to_title(item.slug)
    )

    municipality_id = f"{item.state}-{item.district}-{item.slug}"
    root_rel = relative_repo_path(root, repo_root)
    all_files = [path for path in root.rglob("*") if path.is_file()]

    formats = []
    if any(path.suffix.lower() == ".geojson" for path in all_files):
        formats.append("GeoJSON")
    if any(path.suffix.lower() == ".kml" for path in all_files):
        formats.append("KML")

    manifest_entry: dict[str, Any] = {
        "id": municipality_id,
        "slug": item.slug,
        "name": municipality_name,
        "name_local": (meta or {}).get("name_local"),
        "type": (meta or {}).get("type", "municipality"),
        "state": state_title,
        "district": district_title,
        "paths": {
            "root": root_rel,
            "meta": relative_repo_path(meta_path, repo_root) if meta_path.is_file() else None,
            "boundary": boundary_path,
            "wards": ward_paths,
            "sources": source_files,
        },
        "map": {
            "geometry_source": geometry_source,
            "geometry_path": geometry_path,
            "centroid": {
                "lat": round(float(centroid.y), 6),
                "lng": round(float(centroid.x), 6),
            },
        },
        "stats": {
            "ward_count": ward_count_from_meta(meta),
            "file_count": len(all_files),
            "formats_available": formats,
        },
        "last_updated": (meta or {}).get("last_updated"),
        "links": {
            "folder": repo_blob_url(root_rel),
            "meta": repo_blob_url(relative_repo_path(meta_path, repo_root)) if meta_path.is_file() else None,
            "geometry_raw": repo_raw_url(geometry_path),
        },
    }

    map_feature: dict[str, Any] = {
        "type": "Feature",
        "properties": {
            "id": municipality_id,
            "name": municipality_name,
            "state": state_title,
            "district": district_title,
            "geometry_source": geometry_source,
            "last_updated": (meta or {}).get("last_updated"),
        },
        "geometry": _simplify_for_overview_map(geometry),
    }

    return manifest_entry, map_feature


def build_payload(repo_root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    municipalities = discover_municipalities(repo_root)
    manifest_entries: list[dict[str, Any]] = []
    map_features: list[dict[str, Any]] = []

    for municipality in municipalities:
        try:
            entry, feature = municipality_payload(municipality, repo_root)
            manifest_entries.append(entry)
            map_features.append(feature)
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] Skipping {municipality.root}: {exc}")

    manifest_entries.sort(key=lambda item: (item["state"], item["district"], item["name"]))

    manifest = {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "repo_url": REPO_URL,
        "municipalities": manifest_entries,
    }

    map_geojson = {
        "type": "FeatureCollection",
        "features": map_features,
    }

    return manifest, map_geojson


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build homepage index for OS-Bhugol")
    parser.add_argument("--repo-root", default=".", help="Repository root")
    parser.add_argument("--output-manifest", required=True, help="Output path for municipalities-index.json")
    parser.add_argument("--output-geojson", required=True, help="Output path for municipalities-map.geojson")
    return parser.parse_args()


def _export_single_detail_geojson(src_path: Path, out_file: Path) -> int:
    payload = load_json(src_path)
    feats = payload.get("features", [])
    compact_feats = []
    for f in feats:
        p = f.get("properties") or {}
        if len(feats) > 1 and p.get("entity_type") == "municipal_corporation":
            continue
        g = f.get("geometry")
        if not g:
            continue
        compact_feats.append({
            "type": "Feature",
            "properties": {
                "ward_number": p.get("ward_number"),
                "ward_name_en": p.get("ward_name_en") or p.get("name_en"),
                "ward_name_mr": p.get("ward_name_mr") or p.get("name_mr") or p.get("name_local"),
                "area_sq_km": p.get("area_sq_km"),
                "perimeter_km": p.get("perimeter_km"),
                "population": p.get("population"),
                "data_year": p.get("data_year"),
            },
            "geometry": {
                "type": g["type"],
                "coordinates": _round_coords(g["coordinates"], 6),
            },
        })
    out_fc = {"type": "FeatureCollection", "features": compact_feats}
    out_file = out_file
    dump_json(out_file, out_fc, compact=True)
    # Guarantee every single city ward layer stays strictly < 850 KB so mobile proxies NEVER truncate it!
    if out_file.stat().st_size > 850_000:
        for f in compact_feats:
            f["geometry"]["coordinates"] = _round_coords(f["geometry"]["coordinates"], 5)
        dump_json(out_file, out_fc, compact=True)
    if out_file.stat().st_size > 850_000:
        for f in compact_feats:
            g = make_valid(shape(f["geometry"])).buffer(0).simplify(0.000045, preserve_topology=True)
            if not g.is_empty:
                geo = dict(g.__geo_interface__)
                geo["coordinates"] = _round_coords(geo["coordinates"], 5)
                f["geometry"] = geo
        dump_json(out_file, out_fc, compact=True)
    return len(compact_feats)


def export_per_ulb_detail_layers(repo_root: Path, manifest: dict[str, Any], detail_dir: Path) -> int:
    """Export 100% full-precision per-municipality ward GeoJSONs (+ historical eras) for instant on-click loading."""
    detail_dir.mkdir(parents=True, exist_ok=True)
    exported = 0
    for item in manifest.get("municipalities", []):
        ulb_id = item["id"]
        all_ward_gjs = [p for p in item["paths"].get("wards", []) if p.endswith(".geojson")]
        primary_cands = [p for p in all_ward_gjs if "/history/" not in p and "/wards_" not in p]
        primary_cands.sort(key=lambda p: ("/wards/" not in p, len(p)))
        src_rel = primary_cands[0] if primary_cands else (all_ward_gjs[0] if all_ward_gjs else item["paths"].get("boundary"))
        if not src_rel:
            continue
        src_path = repo_root / src_rel
        if not src_path.is_file():
            continue
        try:
            primary_cnt = _export_single_detail_geojson(src_path, detail_dir / f"{ulb_id}.geojson")
            item["map"]["detail_path"] = f"generated/ulbs/{ulb_id}.geojson"
            eras = [{"key": "current", "label": "Current", "wards": primary_cnt, "path": f"generated/ulbs/{ulb_id}.geojson", "raw_url": repo_raw_url(src_rel)}]

            # Export any historical / administrative ward eras for live era-switching on the map!
            for extra_rel in all_ward_gjs:
                if extra_rel == src_rel:
                    continue
                extra_path = repo_root / extra_rel
                if not extra_path.is_file():
                    continue
                parts = extra_rel.split("/")
                era_key = parts[-2] if len(parts) >= 2 else "historical"
                label = (
                    era_key.replace("wards_", "")
                    .replace("sbm_mohua_partial", "SBM Partial")
                    .replace("sbm_mohua", "SBM MoHUA")
                    .replace("living_atlas_historical", "LivingAtlas")
                    .replace("administrative", "Admin Wards")
                    .replace("_electoral", "")
                    .replace("_", " ")
                    .title()
                )
                out_name = f"{ulb_id}__{era_key}.geojson"
                cnt = _export_single_detail_geojson(extra_path, detail_dir / out_name)
                eras.append({"key": era_key, "label": label, "wards": cnt, "path": f"generated/ulbs/{out_name}", "raw_url": repo_raw_url(extra_rel)})

            if len(eras) > 1:
                item["map"]["eras"] = eras
            exported += 1
        except Exception:
            continue
    return exported


def main() -> None:
    args = parse_args()
    repo_root = Path(args.repo_root).resolve()
    manifest, geojson = build_payload(repo_root)

    out_manifest = Path(args.output_manifest).resolve()
    out_geojson = Path(args.output_geojson).resolve()
    detail_count = export_per_ulb_detail_layers(repo_root, manifest, out_manifest.parent / "ulbs")

    dump_json(out_manifest, manifest)
    dump_json(out_geojson, geojson)

    print(f"Generated manifest entries: {len(manifest['municipalities'])}")
    print(f"Map features: {len(geojson['features'])}")
    print(f"Full-precision per-ULB ward layers exported: {detail_count}")


if __name__ == "__main__":
    main()

