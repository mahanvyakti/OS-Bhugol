"""Stage 5 & 7: Ellipsoidal Geodesic Metrics, Bilingual Enrichment & Multi-Format OS-Bhugol Exporter.

Exports directly from canonical validated polygons to:
  - GeoJSON (RFC 7946, WGS84 EPSG:4326, right-hand rule, 6-decimal precision)
  - KML 2.2 (clean ExtendedData, zero style bloat, MultiPolygon support)
  - ESRI Shapefile (.shp/.shx/.dbf/.prj/.cpg UTF-8, zipped as wards-shp.zip via pure-Python pyshp)
  - TopoJSON (compact shared-arc encoding via topojson)
  - Dissolved Municipal Outer Boundary (boundary.geojson + boundary.kml)
"""

from __future__ import annotations

import json
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import shapefile  # pyshp
import topojson as tp
from pyproj import Geod
from shapely.geometry import MultiPolygon, Polygon, mapping
from shapely.geometry.polygon import orient
from shapely.ops import unary_union
from shapely.validation import make_valid

from .config import to_marathi_numeral

_GEOD = Geod(ellps="WGS84")
_WGS84_PRJ = (
    'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137.0,298.257223563]],'
    'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]]'
)


def geodesic_area_perimeter_km(geom: Polygon | MultiPolygon) -> tuple[float, float]:
    """Exact WGS84 ellipsoidal area (sq km) and perimeter (km)."""
    area_m2, perim_m = _GEOD.geometry_area_perimeter(geom)
    return round(abs(area_m2) / 1e6, 4), round(abs(perim_m) / 1e3, 4)


def _round_coords(obj: Any, decimals: int = 6) -> Any:
    if isinstance(obj, (list, tuple)):
        if obj and isinstance(obj[0], (int, float)):
            return [round(float(v), decimals) for v in obj[:2]]
        return [_round_coords(item, decimals) for item in obj]
    return obj


def _orient_geometry(geom: Polygon | MultiPolygon) -> Polygon | MultiPolygon:
    """Enforce RFC 7946 counter-clockwise exterior rings & clockwise holes."""
    g = make_valid(geom)
    if g.geom_type == "Polygon":
        return orient(g, sign=1.0)
    if g.geom_type == "MultiPolygon":
        return MultiPolygon([orient(p, sign=1.0) for p in g.geoms])
    return g


def build_ward_feature_collection(
    ward_geoms: dict[int, Polygon | MultiPolygon],
    municipality_name_en: str,
    municipality_name_local: str,
    district: str,
    state: str,
    data_year: int,
    source_url: str,
    ward_system: str = "electoral",
    lgd_ulb_code: str | None = None,
    extra_ward_props: dict[int, dict[str, Any]] | None = None,
    author: str = "BhugolForge",
) -> dict[str, Any]:
    today = datetime.now().strftime("%Y-%m-%d")
    features: list[dict[str, Any]] = []

    for wnum in sorted(ward_geoms.keys()):
        geom = _orient_geometry(ward_geoms[wnum])
        area_km2, perim_km = geodesic_area_perimeter_km(geom)
        wstr = str(wnum).zfill(2)
        extra = (extra_ward_props or {}).get(wnum, {})

        props: dict[str, Any] = {
            "name": f"Ward{wstr}",
            "ward_number": int(wnum),
            "ward_name_en": extra.get("ward_name_en") or f"Ward {wstr}",
            "ward_name_mr": extra.get("ward_name_mr") or (f"प्रभाग {to_marathi_numeral(wnum)}" if state.lower() == "maharashtra" else f"Ward {wstr}"),
            "entity_type": "ward",
            "ward_system": ward_system,
            "parent_municipality": municipality_name_en,
            "parent_municipality_mr": municipality_name_local or municipality_name_en,
            "parent_municipality_local": municipality_name_local or municipality_name_en,
            "district": district,
            "district_mr": extra.get("district_mr") or district,
            "state": state,
            "state_mr": "महाराष्ट्र" if state.lower() == "maharashtra" else state,
            "country": "India",
            "country_mr": "भारत",
            "area_sq_km": area_km2,
            "perimeter_km": perim_km,
            "data_year": int(data_year),
            "source_url": source_url,
            "author": author,
            "created_date": today,
        }
        if lgd_ulb_code:
            props["lgd_ulb_code"] = str(lgd_ulb_code)
        for k, v in extra.items():
            if k not in props and v is not None:
                props[k] = v

        geo_dict = mapping(geom)
        geo_dict["coordinates"] = _round_coords(geo_dict["coordinates"], 6)
        # Re-validate after 6-decimal quantization so exported GeoJSON NEVER has rounding pinches!
        from shapely.geometry import shape as _shape
        clean_geom = _orient_geometry(make_valid(_shape(geo_dict)).buffer(0))
        geo_dict = mapping(clean_geom)
        geo_dict["coordinates"] = _round_coords(geo_dict["coordinates"], 6)
        features.append({"type": "Feature", "properties": props, "geometry": geo_dict})

    return {
        "type": "FeatureCollection",
        "name": f"{municipality_name_en} Wards {data_year}",
        "features": features,
    }


def _escape_xml(value: Any) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def export_kml(feature_collection: dict[str, Any], out_kml_path: Path) -> Path:
    """Write clean KML 2.2 with ExtendedData and zero style bloat."""
    doc_name = _escape_xml(feature_collection.get("name", "OS-Bhugol Wards"))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "  <Document>",
        f"    <name>{doc_name}</name>",
        "    <description>Generated by OS-Bhugol BhugolForge (ODbL)</description>",
    ]

    for feat in feature_collection.get("features", []):
        props = feat.get("properties", {})
        geom = feat.get("geometry", {})
        name = _escape_xml(props.get("ward_name_en") or props.get("name_en") or "Feature")
        lines.append("    <Placemark>")
        lines.append(f"      <name>{name}</name>")
        lines.append("      <ExtendedData>")
        for k, v in props.items():
            if v is not None:
                lines.append(f'        <Data name="{_escape_xml(k)}"><value>{_escape_xml(v)}</value></Data>')
        lines.append("      </ExtendedData>")

        gtype = geom.get("type")
        coords = geom.get("coordinates", [])
        polys = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
        if len(polys) > 1:
            lines.append("      <MultiGeometry>")
        for poly_rings in polys:
            if not poly_rings:
                continue
            lines.append("      <Polygon>")
            outer_str = " ".join(f"{c[0]},{c[1]},0" for c in poly_rings[0])
            lines.append(f"        <outerBoundaryIs><LinearRing><tessellate>1</tessellate><coordinates>{outer_str}</coordinates></LinearRing></outerBoundaryIs>")
            for hole in poly_rings[1:]:
                hole_str = " ".join(f"{c[0]},{c[1]},0" for c in hole)
                lines.append(f"        <innerBoundaryIs><LinearRing><tessellate>1</tessellate><coordinates>{hole_str}</coordinates></LinearRing></innerBoundaryIs>")
            lines.append("      </Polygon>")
        if len(polys) > 1:
            lines.append("      </MultiGeometry>")
        lines.append("    </Placemark>")

    lines.extend(["  </Document>", "</kml>"])
    out_kml_path.parent.mkdir(parents=True, exist_ok=True)
    out_kml_path.write_text("\n".join(lines), encoding="utf-8")
    return out_kml_path


def export_shapefile_zip(feature_collection: dict[str, Any], out_zip_path: Path, stem: str = "wards") -> Path:
    """Write a complete UTF-8 WGS84 ESRI Shapefile bundle (.shp/.shx/.dbf/.prj/.cpg) as a ZIP."""
    out_zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = out_zip_path.parent / f"._{stem}_shp_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    shp_base = tmp_dir / stem

    w = shapefile.Writer(str(shp_base), shapeType=shapefile.POLYGON, encoding="utf-8")
    w.field("ward_no", "N", 6, 0)
    w.field("name_en", "C", 80)
    w.field("name_loc", "C", 80)
    w.field("ulb_name", "C", 100)
    w.field("district", "C", 50)
    w.field("state", "C", 50)
    w.field("lgd_ulb", "C", 20)
    w.field("area_km2", "N", 12, 4)
    w.field("perim_km", "N", 12, 4)
    w.field("data_year", "N", 6, 0)
    w.field("ward_sys", "C", 20)

    for feat in feature_collection.get("features", []):
        props = feat.get("properties", {})
        geom = feat.get("geometry", {})
        gtype = geom.get("type")
        coords = geom.get("coordinates", [])
        parts = []
        if gtype == "Polygon":
            parts = coords
        elif gtype == "MultiPolygon":
            for poly in coords:
                parts.extend(poly)
        if not parts:
            continue
        # Shapefile convention: clockwise outer rings, counter-clockwise holes
        w.poly(parts)
        w.record(
            int(props.get("ward_number", 0) or 0),
            str(props.get("ward_name_en") or props.get("name_en") or "")[:80],
            str(props.get("ward_name_mr") or props.get("name_mr") or "")[:80],
            str(props.get("parent_municipality") or props.get("name_en") or "")[:100],
            str(props.get("district", ""))[:50],
            str(props.get("state", ""))[:50],
            str(props.get("lgd_ulb_code", ""))[:20],
            float(props.get("area_sq_km", 0.0) or 0.0),
            float(props.get("perimeter_km", 0.0) or 0.0),
            int(props.get("data_year", 0) or 0),
            str(props.get("ward_system", "electoral"))[:20],
        )
    w.close()

    (tmp_dir / f"{stem}.prj").write_text(_WGS84_PRJ, encoding="utf-8")
    (tmp_dir / f"{stem}.cpg").write_text("UTF-8", encoding="utf-8")

    with zipfile.ZipFile(out_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for ext in (".shp", ".shx", ".dbf", ".prj", ".cpg"):
            fp = tmp_dir / f"{stem}{ext}"
            if fp.is_file():
                zf.write(fp, arcname=f"{stem}{ext}")
                fp.unlink()
    try:
        tmp_dir.rmdir()
    except OSError:
        pass
    return out_zip_path


def export_topojson(feature_collection: dict[str, Any], out_topo_path: Path) -> Path:
    """Write quantized shared-arc TopoJSON (~70-80% smaller than GeoJSON)."""
    out_topo_path.parent.mkdir(parents=True, exist_ok=True)
    topo = tp.Topology(feature_collection, prequantize=True, topology=True)
    out_topo_path.write_text(topo.to_json(), encoding="utf-8")
    return out_topo_path


def export_all_formats(
    feature_collection: dict[str, Any],
    output_dir: Path,
    write_shapefile: bool = True,
    write_topojson: bool = True,
    write_boundary: bool = True,
    municipality_meta: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Export GeoJSON, KML, TopoJSON, Shapefile ZIP, and dissolved municipal boundary."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}

    gj_path = output_dir / "wards.geojson"
    gj_path.write_text(json.dumps(feature_collection, indent=2, ensure_ascii=False), encoding="utf-8")
    written["geojson"] = str(gj_path)

    kml_path = export_kml(feature_collection, output_dir / "wards.kml")
    written["kml"] = str(kml_path)

    if write_topojson:
        try:
            topo_path = export_topojson(feature_collection, output_dir / "wards.topojson")
            written["topojson"] = str(topo_path)
        except Exception:
            pass

    if write_shapefile:
        shp_zip = export_shapefile_zip(feature_collection, output_dir / "wards-shp.zip", stem="wards")
        written["shapefile_zip"] = str(shp_zip)

    if write_boundary and feature_collection.get("features"):
        from shapely.geometry import shape

        geoms = [make_valid(shape(f["geometry"])).buffer(0) for f in feature_collection["features"]]
        dissolved = _orient_geometry(unary_union(geoms))
        area_km2, perim_km = geodesic_area_perimeter_km(dissolved)
        first_p = feature_collection["features"][0]["properties"]
        m_meta = municipality_meta or {}
        b_props = {
            "name": m_meta.get("name") or first_p.get("parent_municipality", "Municipality"),
            "name_en": m_meta.get("name") or first_p.get("parent_municipality", "Municipality"),
            "name_mr": m_meta.get("name_local") or first_p.get("parent_municipality_mr", ""),
            "name_local": m_meta.get("name_local") or first_p.get("parent_municipality_local", ""),
            "entity_type": m_meta.get("type", "municipal_corporation"),
            "district": first_p.get("district", ""),
            "district_mr": first_p.get("district_mr", first_p.get("district", "")),
            "state": first_p.get("state", ""),
            "state_mr": first_p.get("state_mr", first_p.get("state", "")),
            "country": "India",
            "country_mr": "भारत",
            "area_sq_km": area_km2,
            "perimeter_km": perim_km,
            "author": first_p.get("author", "OS-Bhugol / BhugolForge"),
            "source_url": first_p.get("source_url", ""),
            "data_year": first_p.get("data_year", datetime.now().year),
            "created_date": first_p.get("created_date", datetime.now().strftime("%Y-%m-%d")),
        }
        b_geo = mapping(dissolved)
        b_geo["coordinates"] = _round_coords(b_geo["coordinates"], 6)
        b_fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": b_props, "geometry": b_geo}]}
        b_gj = output_dir / "boundary.geojson"
        b_gj.write_text(json.dumps(b_fc, indent=2, ensure_ascii=False), encoding="utf-8")
        export_kml(b_fc, output_dir / "boundary.kml")
        written["boundary_geojson"] = str(b_gj)

    return written
