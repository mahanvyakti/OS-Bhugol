"""Enterprise Official ULB Archive Ingestion Engine for OS-Bhugol.

Ingests, deduplicates, validates, and versions official municipal ward geometries from:
  1. MoHUA Swachh Bharat Mission GIS (`SBM_Wards.parquet`) — 408 MH ULBs (29 Corps + ~380 Nagarpalikas/NPs)
  2. Esri India Living Atlas (`LivingAtlas_Wards.parquet`) — 140+ major Indian corporations + MH historical eras
  3. West Bengal AMRUT GIS (`WB_AMRUT_Wards.parquet`) — official WB municipal wards
  4. DataMeet (`Pune_wards` Admin & PCMC, `Municipal_Spatial_Data` metros like Hyderabad GHMC)

Enforces strict WGS84 bounds, GEOS geometry validity, RFC 7946 winding, canonical district slugs,
and non-destructive historical era preservation under `history/`.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import requests
from shapely import from_wkb
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

from bhugol_forge.config import CACHE_DIR, REPO_ROOT, USER_AGENT, to_marathi_numeral
from bhugol_forge.export import (
    _orient_geometry,
    _round_coords,
    export_kml,
    export_topojson,
    geodesic_area_perimeter_km,
)
from bhugol_forge.quality import compute_topology_metrics
from catalog.maharashtra_corporations import MAHARASHTRA_29_CORPORATIONS

ARCHIVES_DIR = CACHE_DIR / "official_archives"
DATA_INDIA = REPO_ROOT / "data" / "india"
TODAY = datetime.now().strftime("%Y-%m-%d")

# Canonical Maharashtra 29 corporation lookup by Census/SBM ULB code
MH_CORP_BY_ULBCODE: dict[str, str] = {
    "802794": "brihanmumbai-municipal-corporation",
    "802814": "pune-municipal-corporation",
    "802710": "nagpur-municipal-corporation",
    "802787": "thane-municipal-corporation",
    "802811": "pimpri-chinchwad-municipal-corporation",
    "802776": "nashik-municipal-corporation",
    "802790": "kalyan-dombivli-municipal-corporation",
    "802785": "vasai-virar-city-municipal-corporation",
    "802788": "navi-mumbai-municipal-corporation",
    "802765": "chhatrapati-sambhajinagar-municipal-corporation",
    "802856": "solapur-municipal-corporation",
    "802786": "mira-bhayandar-municipal-corporation",
    "802789": "bhiwandi-nizampur-city-municipal-corporation",
    "802690": "amravati-municipal-corporation",
    "802737": "nanded-waghala-city-municipal-corporation",
    "802887": "kolhapur-municipal-corporation",
    "802791": "ulhasnagar-municipal-corporation",
    "802895": "sangli-miraj-kupwad-city-municipal-corporation",
    "802772": "malegaon-municipal-corporation",
    "802653": "jalgaon-city-municipal-corporation",
    "802676": "akola-municipal-corporation",
    "802840": "latur-city-municipal-corporation",
    "802646": "dhule-municipal-corporation",
    "802828": "ahilyanagar-municipal-corporation",
    "802722": "chandrapur-city-municipal-corporation",
    "802753": "parbhani-municipal-corporation",
    "802796": "panvel-municipal-corporation",
    "802884": "ichalkaranji-municipal-corporation",
    "802760": "jalna-city-municipal-corporation",
}
MH_CORP_BY_SLUG = {c["slug"]: c for c in MAHARASHTRA_29_CORPORATIONS}

# Canonical Maharashtra 36 district spelling normalization & centroids (lon, lat) for blank-district fallback
MH_DISTRICT_ALIASES: dict[str, tuple[str, str]] = {
    "ahmednagar": ("ahilyanagar", "Ahilyanagar"),
    "ahmadnagar": ("ahilyanagar", "Ahilyanagar"),
    "ahilyanagar": ("ahilyanagar", "Ahilyanagar"),
    "akola": ("akola", "Akola"),
    "amravati": ("amravati", "Amravati"),
    "aurangabad": ("chhatrapati-sambhajinagar", "Chhatrapati Sambhajinagar"),
    "chhatrapati sambhajinagar": ("chhatrapati-sambhajinagar", "Chhatrapati Sambhajinagar"),
    "beed": ("beed", "Beed"),
    "bid": ("beed", "Beed"),
    "bhandara": ("bhandara", "Bhandara"),
    "buldana": ("buldhana", "Buldhana"),
    "buldhana": ("buldhana", "Buldhana"),
    "chandrapur": ("chandrapur", "Chandrapur"),
    "dhule": ("dhule", "Dhule"),
    "gadchiroli": ("gadchiroli", "Gadchiroli"),
    "gondia": ("gondia", "Gondia"),
    "gondiya": ("gondia", "Gondia"),
    "hingoli": ("hingoli", "Hingoli"),
    "jalgaon": ("jalgaon", "Jalgaon"),
    "jalna": ("jalna", "Jalna"),
    "kolhapur": ("kolhapur", "Kolhapur"),
    "latur": ("latur", "Latur"),
    "mumbai": ("mumbai", "Mumbai"),
    "mumbai city": ("mumbai", "Mumbai"),
    "mumbai suburban": ("mumbai", "Mumbai"),
    "nagpur": ("nagpur", "Nagpur"),
    "nanded": ("nanded", "Nanded"),
    "nandurbar": ("nandurbar", "Nandurbar"),
    "nashik": ("nashik", "Nashik"),
    "nasik": ("nashik", "Nashik"),
    "osmanabad": ("dharashiv", "Dharashiv"),
    "dharashiv": ("dharashiv", "Dharashiv"),
    "palghar": ("palghar", "Palghar"),
    "parbhani": ("parbhani", "Parbhani"),
    "pune": ("pune", "Pune"),
    "raigad": ("raigad", "Raigad"),
    "raigarh": ("raigad", "Raigad"),
    "ratnagiri": ("ratnagiri", "Ratnagiri"),
    "sangli": ("sangli", "Sangli"),
    "satara": ("satara", "Satara"),
    "sindhudurg": ("sindhudurg", "Sindhudurg"),
    "solapur": ("solapur", "Solapur"),
    "thane": ("thane", "Thane"),
    "wardha": ("wardha", "Wardha"),
    "washim": ("washim", "Washim"),
    "yavatmal": ("yavatmal", "Yavatmal"),
}

MH_DISTRICT_CENTROIDS: dict[str, tuple[float, float, str]] = {
    "ahilyanagar": (74.74, 19.09, "Ahilyanagar"),
    "akola": (77.00, 20.70, "Akola"),
    "amravati": (77.75, 20.93, "Amravati"),
    "beed": (75.76, 18.99, "Beed"),
    "bhandara": (79.65, 21.17, "Bhandara"),
    "buldhana": (76.18, 20.53, "Buldhana"),
    "chandrapur": (79.30, 19.96, "Chandrapur"),
    "chhatrapati-sambhajinagar": (75.34, 19.88, "Chhatrapati Sambhajinagar"),
    "dharashiv": (76.04, 18.18, "Dharashiv"),
    "dhule": (74.77, 20.90, "Dhule"),
    "gadchiroli": (80.00, 20.18, "Gadchiroli"),
    "gondia": (80.19, 21.46, "Gondia"),
    "hingoli": (77.15, 19.72, "Hingoli"),
    "jalgaon": (75.56, 21.00, "Jalgaon"),
    "jalna": (75.88, 19.84, "Jalna"),
    "kolhapur": (74.24, 16.70, "Kolhapur"),
    "latur": (76.56, 18.40, "Latur"),
    "mumbai": (72.88, 19.08, "Mumbai"),
    "nagpur": (79.09, 21.15, "Nagpur"),
    "nanded": (77.32, 19.16, "Nanded"),
    "nandurbar": (74.24, 21.37, "Nandurbar"),
    "nashik": (73.79, 20.00, "Nashik"),
    "palghar": (72.77, 19.70, "Palghar"),
    "parbhani": (76.77, 19.26, "Parbhani"),
    "pune": (73.86, 18.52, "Pune"),
    "raigad": (73.18, 18.51, "Raigad"),
    "ratnagiri": (73.30, 16.99, "Ratnagiri"),
    "sangli": (74.58, 16.85, "Sangli"),
    "satara": (74.00, 17.69, "Satara"),
    "sindhudurg": (73.68, 16.17, "Sindhudurg"),
    "solapur": (75.91, 17.66, "Solapur"),
    "thane": (73.05, 19.25, "Thane"),
    "wardha": (78.60, 20.74, "Wardha"),
    "washim": (77.14, 20.11, "Washim"),
    "yavatmal": (78.12, 20.39, "Yavatmal"),
}

# LivingAtlas Maharashtra layer -> canonical corp slug
LA_MH_LAYER_MAP: dict[str, str] = {
    "Greater Mumbai Wards": "brihanmumbai-municipal-corporation",
    "Nagpur Wards": "nagpur-municipal-corporation",
    "Thane_Ward_Boundary": "thane-municipal-corporation",
    "Nashik_Ward_Boundary": "nashik-municipal-corporation",
    "Kalyan Dombivli Ward Boundary": "kalyan-dombivli-municipal-corporation",
    "Vasai_Virar_Ward_Boundary": "vasai-virar-city-municipal-corporation",
    "Aurangabad_Ward_Boundary": "chhatrapati-sambhajinagar-municipal-corporation",
    "Solapur Ward Boundary": "solapur-municipal-corporation",
    "Amravati Ward Boundary": "amravati-municipal-corporation",
    "Nanded Waghala Ward Boundary": "nanded-waghala-city-municipal-corporation",
    "Kohlapur Ward Boundary": "kolhapur-municipal-corporation",
    "Sangli Ward Boundary": "sangli-miraj-kupwad-city-municipal-corporation",
    "Jalna Ward Boundary": "jalna-city-municipal-corporation",
}

# Selected high-value Pan-India corporations from LivingAtlas -> (state_slug, state_title, district_slug, district_title, ulb_slug, ulb_title, data_year)
PAN_INDIA_LIVING_ATLAS_MAP: dict[str, tuple[str, str, str, str, str, str, int]] = {
    "Delhi_Ward_Boundary_2022": ("delhi", "Delhi", "new-delhi", "New Delhi", "municipal-corporation-of-delhi", "Municipal Corporation of Delhi", 2022),
    "Bengaluru Ward Boundary": ("karnataka", "Karnataka", "bengaluru-urban", "Bengaluru Urban", "bruhat-bengaluru-mahanagara-palike", "Bruhat Bengaluru Mahanagara Palike", 2015),
    "Chennai Wards": ("tamil-nadu", "Tamil Nadu", "chennai", "Chennai", "greater-chennai-corporation", "Greater Chennai Corporation", 2022),
    "Kolkata_Municipal_Wards2023": ("west-bengal", "West Bengal", "kolkata", "Kolkata", "kolkata-municipal-corporation", "Kolkata Municipal Corporation", 2023),
    "Ahmedabad Wards": ("gujarat", "Gujarat", "ahmedabad", "Ahmedabad", "ahmedabad-municipal-corporation", "Ahmedabad Municipal Corporation", 2021),
    "Jaipur Nagar Nigam (Greater) Wards": ("rajasthan", "Rajasthan", "jaipur", "Jaipur", "jaipur-greater-municipal-corporation", "Jaipur Greater Municipal Corporation", 2020),
    "Lucknow Wards": ("uttar-pradesh", "Uttar Pradesh", "lucknow", "Lucknow", "lucknow-municipal-corporation", "Lucknow Municipal Corporation", 2022),
    "Kanpur Wards": ("uttar-pradesh", "Uttar Pradesh", "kanpur-nagar", "Kanpur Nagar", "kanpur-municipal-corporation", "Kanpur Municipal Corporation", 2022),
    "Agra Ward Boundary": ("uttar-pradesh", "Uttar Pradesh", "agra", "Agra", "agra-municipal-corporation", "Agra Municipal Corporation", 2022),
    "Varanasi Wards": ("uttar-pradesh", "Uttar Pradesh", "varanasi", "Varanasi", "varanasi-municipal-corporation", "Varanasi Municipal Corporation", 2022),
    "Prayagraj Ward Boundary": ("uttar-pradesh", "Uttar Pradesh", "prayagraj", "Prayagraj", "prayagraj-municipal-corporation", "Prayagraj Municipal Corporation", 2022),
    "Ghaziabad Wards": ("uttar-pradesh", "Uttar Pradesh", "ghaziabad", "Ghaziabad", "ghaziabad-municipal-corporation", "Ghaziabad Municipal Corporation", 2022),
    "Bhopal Wards": ("madhya-pradesh", "Madhya Pradesh", "bhopal", "Bhopal", "bhopal-municipal-corporation", "Bhopal Municipal Corporation", 2022),
    "Gwalior Ward Boundary": ("madhya-pradesh", "Madhya Pradesh", "gwalior", "Gwalior", "gwalior-municipal-corporation", "Gwalior Municipal Corporation", 2022),
    "Ujjain Ward Boundary": ("madhya-pradesh", "Madhya Pradesh", "ujjain", "Ujjain", "ujjain-municipal-corporation", "Ujjain Municipal Corporation", 2022),
    "Patna Wards": ("bihar", "Bihar", "patna", "Patna", "patna-municipal-corporation", "Patna Municipal Corporation", 2022),
    "Kochi Ward Boundary": ("kerala", "Kerala", "ernakulam", "Ernakulam", "kochi-municipal-corporation", "Kochi Municipal Corporation", 2020),
    "Bhubaneswar_Ward_Boundary": ("odisha", "Odisha", "khordha", "Khordha", "bhubaneswar-municipal-corporation", "Bhubaneswar Municipal Corporation", 2022),
    "Guwahati_Ward_Boundary": ("assam", "Assam", "kamrup-metropolitan", "Kamrup Metropolitan", "guwahati-municipal-corporation", "Guwahati Municipal Corporation", 2022),
    "Dehradun Ward Boundary": ("uttarakhand", "Uttarakhand", "dehradun", "Dehradun", "dehradun-municipal-corporation", "Dehradun Municipal Corporation", 2022),
    "Raipur_Ward_Boundary": ("chhattisgarh", "Chhattisgarh", "raipur", "Raipur", "raipur-municipal-corporation", "Raipur Municipal Corporation", 2022),
    "Ranchi Wards": ("jharkhand", "Jharkhand", "ranchi", "Ranchi", "ranchi-municipal-corporation", "Ranchi Municipal Corporation", 2022),
    "Sri_Nagar_Ward_Boundary": ("jammu-and-kashmir", "Jammu and Kashmir", "srinagar", "Srinagar", "srinagar-municipal-corporation", "Srinagar Municipal Corporation", 2020),
    "Jammu Ward Boundary": ("jammu-and-kashmir", "Jammu and Kashmir", "jammu", "Jammu", "jammu-municipal-corporation", "Jammu Municipal Corporation", 2020),
    "Coimbatore Ward Boundary": ("tamil-nadu", "Tamil Nadu", "coimbatore", "Coimbatore", "coimbatore-municipal-corporation", "Coimbatore Municipal Corporation", 2022),
    "Madurai Ward Boundary": ("tamil-nadu", "Tamil Nadu", "madurai", "Madurai", "madurai-municipal-corporation", "Madurai Municipal Corporation", 2022),
    "Vishakhapatnam Ward Boundary": ("andhra-pradesh", "Andhra Pradesh", "visakhapatnam", "Visakhapatnam", "greater-visakhapatnam-municipal-corporation", "Greater Visakhapatnam Municipal Corporation", 2021),
    "Tirupati_Ward_Boundary": ("andhra-pradesh", "Andhra Pradesh", "tirupati", "Tirupati", "tirupati-municipal-corporation", "Tirupati Municipal Corporation", 2021),
    "Warangal Ward Boundary": ("telangana", "Telangana", "warangal", "Warangal", "greater-warangal-municipal-corporation", "Greater Warangal Municipal Corporation", 2021),
    "Vadodara_Ward_map": ("gujarat", "Gujarat", "vadodara", "Vadodara", "vadodara-municipal-corporation", "Vadodara Municipal Corporation", 2021),
    "Rajkot_Ward_Boundary": ("gujarat", "Gujarat", "rajkot", "Rajkot", "rajkot-municipal-corporation", "Rajkot Municipal Corporation", 2021),
    "Amritsar_Ward_Boundary": ("punjab", "Punjab", "amritsar", "Amritsar", "amritsar-municipal-corporation", "Amritsar Municipal Corporation", 2021),
    "Ludhiana_Ward_Boundary": ("punjab", "Punjab", "ludhiana", "Ludhiana", "ludhiana-municipal-corporation", "Ludhiana Municipal Corporation", 2021),
    "Jodhpur Wards": ("rajasthan", "Rajasthan", "jodhpur", "Jodhpur", "jodhpur-municipal-corporation", "Jodhpur Municipal Corporation", 2020),
    "Kota_Ward_Boundary": ("rajasthan", "Rajasthan", "kota", "Kota", "kota-municipal-corporation", "Kota Municipal Corporation", 2020),
    "Udaipur Ward Boundary": ("rajasthan", "Rajasthan", "udaipur", "Udaipur", "udaipur-municipal-corporation", "Udaipur Municipal Corporation", 2020),
    "Hubballi Dharwad Ward Boundary": ("karnataka", "Karnataka", "dharwad", "Dharwad", "hubballi-dharwad-municipal-corporation", "Hubballi-Dharwad Municipal Corporation", 2021),
    "Mangalore Ward Boundary": ("karnataka", "Karnataka", "dakshina-kannada", "Dakshina Kannada", "mangaluru-city-corporation", "Mangaluru City Corporation", 2021),
    "Belagavi Ward Boundary": ("karnataka", "Karnataka", "belagavi", "Belagavi", "belagavi-city-corporation", "Belagavi City Corporation", 2021),
    "Gangtok_Ward_Boundary": ("sikkim", "Sikkim", "gangtok", "Gangtok", "gangtok-municipal-corporation", "Gangtok Municipal Corporation", 2021),
    "Aizawl Ward Boundary": ("mizoram", "Mizoram", "aizawl", "Aizawl", "aizawl-municipal-corporation", "Aizawl Municipal Corporation", 2021),
    "Kohima_Ward_Boundary": ("nagaland", "Nagaland", "kohima", "Kohima", "kohima-municipal-council", "Kohima Municipal Council", 2021),
    "Itanagar Ward Boundary": ("arunachal-pradesh", "Arunachal Pradesh", "papum-pare", "Papum Pare", "itanagar-municipal-corporation", "Itanagar Municipal Corporation", 2021),
    "Agartala Ward Boundary": ("tripura", "Tripura", "west-tripura", "West Tripura", "agartala-municipal-corporation", "Agartala Municipal Corporation", 2021),
    "Leh Ward Boundary": ("ladakh", "Ladakh", "leh", "Leh", "leh-municipal-committee", "Leh Municipal Committee", 2021),
    "Dharamshala Wards": ("himachal-pradesh", "Himachal Pradesh", "kangra", "Kangra", "dharamshala-municipal-corporation", "Dharamshala Municipal Corporation", 2021),
}


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return re.sub(r"-+", "-", s) or "unknown"


def clean_polygon(wkb_bytes: bytes, bounds_check: tuple[float, float, float, float]) -> Polygon | MultiPolygon | None:
    if not wkb_bytes:
        return None
    try:
        g = from_wkb(wkb_bytes)
        if g is None or g.is_empty:
            return None
        g = make_valid(g).buffer(0)
        if g.geom_type == "GeometryCollection":
            polys = [p for p in g.geoms if p.geom_type in ("Polygon", "MultiPolygon") and not p.is_empty]
            if not polys:
                return None
            g = unary_union(polys)
        if g.geom_type not in ("Polygon", "MultiPolygon") or g.is_empty or g.area <= 1e-10:
            return None
        minx, miny, maxx, maxy = g.bounds
        bx0, by0, bx1, by1 = bounds_check
        if not (bx0 <= minx and maxx <= bx1 and by0 <= miny and maxy <= by1):
            return None
        # Gentle 1m simplification ONLY if extremely dense (> 500 vertices) to keep Git fast & clean
        n_verts = len(g.exterior.coords) if g.geom_type == "Polygon" else sum(len(p.exterior.coords) for p in g.geoms)
        if n_verts > 500:
            g = make_valid(g.simplify(0.000012, preserve_topology=True)).buffer(0)
            if g.geom_type not in ("Polygon", "MultiPolygon") or g.is_empty:
                return None
        return _orient_geometry(g)
    except Exception:
        return None


def resolve_mh_district(raw_dist: str, centroid_lon: float, centroid_lat: float) -> tuple[str, str]:
    key = re.sub(r"\s+", " ", (raw_dist or "").strip().lower())
    if key in MH_DISTRICT_ALIASES:
        return MH_DISTRICT_ALIASES[key]
    # Fallback: nearest Maharashtra district centroid
    best_slug, best_title, best_d = "pune", "Pune", 1e9
    for dslug, (dlon, dlat, dtitle) in MH_DISTRICT_CENTROIDS.items():
        d = (dlon - centroid_lon) ** 2 + (dlat - centroid_lat) ** 2
        if d < best_d:
            best_d = d
            best_slug, best_title = dslug, dtitle
    return best_slug, best_title


def infer_mh_ulb_type(ulb_name: str, slug: str, ward_count: int) -> str:
    if slug in MH_CORP_BY_SLUG:
        return "municipal_corporation"
    low = ulb_name.lower()
    if "cantonment" in low or low.endswith("cb"):
        return "cantonment_board"
    if "nagar panchayat" in low or "n.p." in low or low.endswith(" np"):
        return "nagar_panchayat"
    if "municipal corporation" in low or "mahanagar" in low:
        return "municipal_corporation"
    if ward_count <= 17 and "council" not in low and "parishad" not in low:
        return "nagar_panchayat"
    return "municipal_council"


def parse_int_ward(raw_code: Any, raw_name: Any, fallback_idx: int) -> int:
    for cand in (raw_code, raw_name):
        if cand is None:
            continue
        s = str(cand).strip()
        m = re.search(r"(\d+)", s)
        if m:
            v = int(m.group(1))
            if 1 <= v <= 500:
                return v
    return fallback_idx


def write_ulb_dataset(
    ulb_dir: Path,
    features_spec: list[dict[str, Any]],
    ulb_name: str,
    ulb_name_local: str,
    ulb_type: str,
    district_title: str,
    state_title: str,
    data_year: int,
    source_title: str,
    source_url: str,
    source_dept: str,
    era_subdir: str | None = None,  # None => write as current `wards/`; else `history/{era_subdir}/`
    lgd_or_ulb_code: str | None = None,
    write_kml_and_topo: bool = False,
    ward_system: str = "electoral",
) -> dict[str, Any] | None:
    if len(features_spec) < 3:
        return None

    # Deduplicate ward numbers cleanly
    seen_nums: set[int] = set()
    geojson_features: list[dict[str, Any]] = []
    geoms_for_union: list[Polygon | MultiPolygon] = []

    for idx, spec in enumerate(features_spec, start=1):
        geom = spec["geom"]
        wnum = spec["ward_number"]
        while wnum in seen_nums:
            wnum += 1
        seen_nums.add(wnum)

        area_km2, perim_km = geodesic_area_perimeter_km(geom)
        wstr = str(wnum).zfill(2)
        wname_en = spec.get("ward_name_en") or f"Ward {wstr}"
        wname_mr = (
            spec.get("ward_name_local")
            or (f"प्रभाग {to_marathi_numeral(wnum)}" if state_title.lower() == "maharashtra" else wname_en)
        )

        props: dict[str, Any] = {
            "ward_number": int(wnum),
            "ward_name_en": wname_en,
            "ward_name_mr": wname_mr,
            "entity_type": "ward",
            "ward_system": ward_system,
            "parent_municipality": ulb_name,
            "parent_municipality_local": ulb_name_local or ulb_name,
            "district": district_title,
            "state": state_title,
            "country": "India",
            "area_sq_km": area_km2,
            "perimeter_km": perim_km,
            "data_year": int(data_year),
            "source_url": source_url,
            "created_date": TODAY,
        }
        if lgd_or_ulb_code:
            props["ulb_code"] = str(lgd_or_ulb_code)
        for k, v in (spec.get("extra") or {}).items():
            if v is not None and str(v).strip() != "":
                props[k] = v

        geo_dict = mapping(geom)
        geo_dict["coordinates"] = _round_coords(geo_dict["coordinates"], 6)
        # Re-validate after rounding so zero GEOS errors ever enter Git
        clean_g = _orient_geometry(make_valid(shape(geo_dict)).buffer(0))
        if clean_g.geom_type not in ("Polygon", "MultiPolygon") or clean_g.is_empty:
            continue
        geo_dict = mapping(clean_g)
        geo_dict["coordinates"] = _round_coords(geo_dict["coordinates"], 6)

        geojson_features.append({"type": "Feature", "properties": props, "geometry": geo_dict})
        geoms_for_union.append(clean_g)

    if len(geojson_features) < 3:
        return None

    geojson_features.sort(key=lambda f: f["properties"]["ward_number"])
    dissolved = _orient_geometry(make_valid(unary_union(geoms_for_union)).buffer(0))
    if dissolved.geom_type not in ("Polygon", "MultiPolygon") or dissolved.is_empty:
        return None
    b_area, b_perim = geodesic_area_perimeter_km(dissolved)
    cent = dissolved.centroid

    # Compute topology diagnostics
    topo = compute_topology_metrics({i + 1: g for i, g in enumerate(geoms_for_union)})
    if topo["overlap_pct"] > 12.0:
        # Reject grossly corrupted overlapping datasets automatically!
        return {"skipped": True, "reason": f"excessive_overlap_{topo['overlap_pct']:.1f}%", "ulb": ulb_name}

    fc = {
        "type": "FeatureCollection",
        "name": f"{ulb_name} Wards ({data_year})",
        "features": geojson_features,
    }

    target_dir = (ulb_dir / "history" / era_subdir) if era_subdir else (ulb_dir / "wards")
    target_dir.mkdir(parents=True, exist_ok=True)
    gj_path = target_dir / "wards.geojson"
    gj_path.write_text(json.dumps(fc, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")

    if write_kml_and_topo:
        export_kml(fc, target_dir / "wards.kml")
        try:
            export_topojson(fc, target_dir / "wards.topojson")
        except Exception:
            pass

    # Write boundary.geojson only if writing primary `wards/` and no boundary already exists
    boundary_path = ulb_dir / "boundary.geojson"
    if era_subdir is None and not boundary_path.is_file():
        b_geo = mapping(dissolved)
        b_geo["coordinates"] = _round_coords(b_geo["coordinates"], 6)
        b_fc = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {
                        "name_en": ulb_name,
                        "name_local": ulb_name_local or ulb_name,
                        "entity_type": ulb_type,
                        "district": district_title,
                        "state": state_title,
                        "country": "India",
                        "area_sq_km": b_area,
                        "perimeter_km": b_perim,
                        "source_url": source_url,
                        "created_date": TODAY,
                    },
                    "geometry": b_geo,
                }
            ],
        }
        boundary_path.write_text(json.dumps(b_fc, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")

    # Create or non-destructively update `_meta.json`
    meta_path = ulb_dir / "_meta.json"
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        meta = {
            "name": ulb_name,
            "name_local": ulb_name_local or ulb_name,
            "type": ulb_type,
            "parent": {"district": district_title, "state": state_title, "country": "India"},
            "location": {"lat": round(float(cent.y), 5), "lng": round(float(cent.x), 5)},
            "units": {},
            "sources": [],
            "data_files": {},
            "contributors": ["@mahanvyakti", "BhugolForge"],
            "created": TODAY,
            "last_updated": TODAY,
        }

    if lgd_or_ulb_code:
        meta["ulb_code"] = str(lgd_or_ulb_code)
    meta.setdefault("units", {})
    meta.setdefault("data_files", {})
    meta.setdefault("sources", [])
    meta.setdefault("quality_metrics", {})

    key = era_subdir if era_subdir else "wards"
    meta["units"][key] = len(geojson_features)
    rel_gj = f"history/{era_subdir}/wards.geojson" if era_subdir else "wards/wards.geojson"
    df_entry: dict[str, str] = {"geojson": rel_gj}
    if write_kml_and_topo:
        df_entry["kml"] = f"history/{era_subdir}/wards.kml" if era_subdir else "wards/wards.kml"
        df_entry["topojson"] = f"history/{era_subdir}/wards.topojson" if era_subdir else "wards/wards.topojson"
    meta["data_files"][key] = df_entry
    meta["quality_metrics"][key] = {
        "ward_count": len(geojson_features),
        "area_sq_km": b_area,
        "overlap_ratio_pct": round(topo["overlap_pct"], 4),
        "invalid_geometries": topo["invalid_count"],
        "ward_system": ward_system,
        "data_year": int(data_year),
    }

    if not any(s.get("title") == source_title for s in meta["sources"]):
        meta["sources"].append({
            "title": source_title,
            "type": "official_gis_archive",
            "url": source_url,
            "accessed": TODAY,
            "department": source_dept,
        })
    meta["last_updated"] = TODAY
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

    # Ensure sources/README.md exists with clear provenance
    src_readme = ulb_dir / "sources" / "README.md"
    if not src_readme.is_file():
        src_readme.parent.mkdir(parents=True, exist_ok=True)
        src_readme.write_text(
            f"# Source Attribution — {ulb_name}\n\n"
            f"- **Primary Official Source:** {source_title}\n"
            f"- **Department / Agency:** {source_dept}\n"
            f"- **Archive URL:** {source_url}\n"
            f"- **ULB / Census Code:** `{lgd_or_ulb_code or 'N/A'}`\n"
            f"- **Ingested & Topology-Validated:** {TODAY} via OS-Bhugol BhugolForge\n"
            f"- **License:** ODbL (open government boundary facts)\n",
            encoding="utf-8",
        )

    return {
        "ulb": ulb_name,
        "state": state_title,
        "district": district_title,
        "type": ulb_type,
        "era": key,
        "wards": len(geojson_features),
        "area_sq_km": b_area,
        "overlap_pct": round(topo["overlap_pct"], 3),
    }


def ingest_maharashtra_sbm() -> list[dict[str, Any]]:
    """Ingest all validated Maharashtra ULBs (29 Corporations + ~380 Nagarpalikas/NPs) from MoHUA SBM_Wards."""
    sbm_path = ARCHIVES_DIR / "SBM_Wards.parquet"
    tbl = pq.read_table(
        sbm_path,
        columns=["statename", "districtname", "ulbname", "ulbcode", "wardname", "wardcode", "updateddate", "geometry"],
    )
    d = tbl.to_pydict()
    n = len(d["statename"])

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for i in range(n):
        st = str(d["statename"][i] or "").strip()
        if "maha" not in st.lower():
            continue
        ucode = str(d["ulbcode"][i] or "").strip()
        uname = str(d["ulbname"][i] or "").strip()
        key = ucode if ucode else f"name:{uname.lower()}"
        groups[key].append({
            "district": str(d["districtname"][i] or "").strip(),
            "ulbname": uname,
            "ulbcode": ucode,
            "wardname": str(d["wardname"][i] or "").strip(),
            "wardcode": str(d["wardcode"][i] or "").strip(),
            "updated": str(d["updateddate"][i] or ""),
            "wkb": d["geometry"][i],
        })

    results: list[dict[str, Any]] = []
    mh_bounds = (72.5, 15.5, 81.0, 22.2)

    for key, rows in sorted(groups.items()):
        ucode = rows[0]["ulbcode"]
        raw_names = Counter(r["ulbname"] for r in rows if r["ulbname"])
        raw_name = raw_names.most_common(1)[0][0] if raw_names else key
        raw_dists = Counter(r["district"] for r in rows if r["district"])
        raw_dist = raw_dists.most_common(1)[0][0] if raw_dists else ""

        features_spec = []
        for idx, r in enumerate(rows, start=1):
            g = clean_polygon(r["wkb"], mh_bounds)
            if g is None:
                continue
            wnum = parse_int_ward(r["wardcode"], r["wardname"], idx)
            features_spec.append({
                "geom": g,
                "ward_number": wnum,
                "ward_name_en": r["wardname"] or f"Ward {str(wnum).zfill(2)}",
                "extra": {"sbm_ward_code": r["wardcode"]},
            })
        if len(features_spec) < 3:
            continue

        # Determine if this is one of the 29 official Maharashtra Municipal Corporations
        if ucode in MH_CORP_BY_ULBCODE:
            slug = MH_CORP_BY_ULBCODE[ucode]
            corp = MH_CORP_BY_SLUG[slug]
            dist_slug = corp["district"]
            dist_title = corp["district_title"]
            ulb_name = corp["name"]
            ulb_local = corp["name_local"]
            ulb_type = "municipal_corporation"
            is_corp = True
        else:
            cent = unary_union([f["geom"] for f in features_spec]).centroid
            dist_slug, dist_title = resolve_mh_district(raw_dist, float(cent.x), float(cent.y))
            ulb_name = re.sub(r"\s+", " ", raw_name.replace("_", " ")).strip().title()
            ulb_local = ulb_name
            slug = slugify(ulb_name)
            ulb_type = infer_mh_ulb_type(ulb_name, slug, len(features_spec))
            is_corp = False

        ulb_dir = DATA_INDIA / "maharashtra" / "districts" / dist_slug / "municipalities" / slug
        # Preserve existing 2025 verified wards (e.g. Pune, Parbhani, Nanded) untouched — archive SBM into history/!
        existing_current = (ulb_dir / "wards" / "wards.geojson").is_file()
        # Special case: BMC in SBM has only 21 partial wards; LivingAtlas has all 227 -> put BMC SBM into history!
        if slug == "brihanmumbai-municipal-corporation":
            era_subdir = "sbm_mohua_partial"
        elif existing_current:
            era_subdir = "sbm_mohua"
        else:
            era_subdir = None

        rec = write_ulb_dataset(
            ulb_dir=ulb_dir,
            features_spec=features_spec,
            ulb_name=ulb_name,
            ulb_name_local=ulb_local,
            ulb_type=ulb_type,
            district_title=dist_title,
            state_title="Maharashtra",
            data_year=2022,
            source_title="Swachh Bharat Mission (Urban) Official ULB Wards GIS",
            source_url="https://github.com/ramSeraph/indian_admin_boundaries/releases/tag/urban",
            source_dept="Ministry of Housing and Urban Affairs (MoHUA), Govt. of India",
            era_subdir=era_subdir,
            lgd_or_ulb_code=ucode or None,
            write_kml_and_topo=is_corp,
            ward_system="electoral",
        )
        if rec:
            results.append(rec)
    return results


def ingest_living_atlas() -> list[dict[str, Any]]:
    """Ingest Maharashtra LivingAtlas (historical/BMC 227) + 46 major Pan-India municipal corporations."""
    la_path = ARCHIVES_DIR / "LivingAtlas_Wards.parquet"
    cols = [
        "layer", "Town_LGD_Code", "Ward_LGD_Code", "Ward_LGD_Name",
        "SourceWardName", "SourceWardCode", "ward_name", "ward_code",
        "wardname", "wardcode", "standwardname", "lgd_code", "ZoneName",
        "totalpop", "total_population_in_2011", "poptotal", "population",
        "geometry",
    ]
    tbl = pq.read_table(la_path, columns=cols)
    d = tbl.to_pydict()
    n = len(d["layer"])

    by_layer: dict[str, list[int]] = defaultdict(list)
    for i in range(n):
        by_layer[str(d["layer"][i])].append(i)

    results: list[dict[str, Any]] = []
    india_bounds = (68.0, 6.5, 97.6, 37.5)

    def _first_val(idx: int, keys: list[str]) -> Any:
        for k in keys:
            v = d[k][idx]
            if v is not None and str(v).strip() != "":
                return v
        return None

    def _build_specs(idxs: list[int]) -> tuple[list[dict[str, Any]], str | None]:
        specs = []
        ulb_lgd = None
        for seq, i in enumerate(idxs, start=1):
            g = clean_polygon(d["geometry"][i], india_bounds)
            if g is None:
                continue
            wcode = _first_val(i, ["SourceWardCode", "ward_code", "wardcode", "Ward_LGD_Code"])
            wname = _first_val(i, ["Ward_LGD_Name", "SourceWardName", "standwardname", "ward_name", "wardname"])
            if ulb_lgd is None:
                c = _first_val(i, ["Town_LGD_Code", "lgd_code"])
                if c is not None:
                    ulb_lgd = str(c).strip()
            pop = _first_val(i, ["total_population_in_2011", "totalpop", "poptotal", "population"])
            zone = _first_val(i, ["ZoneName"])
            wnum = parse_int_ward(wcode, wname, seq)
            extra = {}
            if pop is not None:
                try:
                    extra["population"] = int(float(pop))
                except Exception:
                    pass
            if zone is not None:
                extra["zone_name"] = str(zone).strip()
            if _first_val(i, ["Ward_LGD_Code"]):
                extra["lgd_ward_code"] = str(_first_val(i, ["Ward_LGD_Code"])).strip()
            specs.append({
                "geom": g,
                "ward_number": wnum,
                "ward_name_en": str(wname).strip() if wname else f"Ward {str(wnum).zfill(2)}",
                "extra": extra,
            })
        return specs, ulb_lgd

    # Part A: Maharashtra LivingAtlas layers (BMC 227 primary; others into history/living_atlas_historical!)
    for layer, corp_slug in LA_MH_LAYER_MAP.items():
        idxs = by_layer.get(layer)
        if not idxs:
            continue
        specs, lgd = _build_specs(idxs)
        corp = MH_CORP_BY_SLUG[corp_slug]
        ulb_dir = DATA_INDIA / "maharashtra" / "districts" / corp["district"] / "municipalities" / corp_slug
        # BMC has all 227 wards here -> make it primary `wards/`; for others already populated from SBM/2025 -> `history/living_atlas/`!
        existing_current = (ulb_dir / "wards" / "wards.geojson").is_file()
        era_subdir = "living_atlas_historical" if existing_current else None
        rec = write_ulb_dataset(
            ulb_dir=ulb_dir,
            features_spec=specs,
            ulb_name=corp["name"],
            ulb_name_local=corp["name_local"],
            ulb_type="municipal_corporation",
            district_title=corp["district_title"],
            state_title="Maharashtra",
            data_year=2017 if era_subdir else 2022,
            source_title=f"Esri India Living Atlas — {layer}",
            source_url="https://github.com/ramSeraph/indian_admin_boundaries/releases/tag/urban",
            source_dept="Esri India Living Atlas / Municipal Corporation",
            era_subdir=era_subdir,
            lgd_or_ulb_code=lgd,
            write_kml_and_topo=True,
        )
        if rec:
            results.append(rec)

    # Part B: 46 Major Pan-India Municipal Corporations across 24 States/UTs!
    for layer, (st_slug, st_title, dt_slug, dt_title, ulb_slug, ulb_title, yr) in PAN_INDIA_LIVING_ATLAS_MAP.items():
        idxs = by_layer.get(layer)
        if not idxs:
            continue
        specs, lgd = _build_specs(idxs)
        ulb_dir = DATA_INDIA / st_slug / "districts" / dt_slug / "municipalities" / ulb_slug
        rec = write_ulb_dataset(
            ulb_dir=ulb_dir,
            features_spec=specs,
            ulb_name=ulb_title,
            ulb_name_local=ulb_title,
            ulb_type="municipal_corporation",
            district_title=dt_title,
            state_title=st_title,
            data_year=yr,
            source_title=f"Esri India Living Atlas — {layer}",
            source_url="https://github.com/ramSeraph/indian_admin_boundaries/releases/tag/urban",
            source_dept=f"{ulb_title} / Esri India Living Atlas",
            era_subdir=None,
            lgd_or_ulb_code=lgd,
            write_kml_and_topo=True,
        )
        if rec:
            results.append(rec)

    return results


def ingest_datameet_historical_and_metros() -> list[dict[str, Any]]:
    """Fetch selected authoritative DataMeet datasets: Pune Admin Wards, PCMC historical, Hyderabad GHMC 150."""
    targets = [
        # Pune 15 Administrative Wards (Regional Ward Offices) -> Pune history/administrative!
        {
            "url": "https://raw.githubusercontent.com/datameet/Pune_wards/master/GeoData/pune-admin-wards.geojson",
            "ulb_dir": DATA_INDIA / "maharashtra/districts/pune/municipalities/pune-municipal-corporation",
            "name": "Pune Municipal Corporation",
            "local": "पुणे महानगरपालिका",
            "type": "municipal_corporation",
            "district": "Pune",
            "state": "Maharashtra",
            "year": 2017,
            "era": "administrative",
            "ward_system": "administrative",
            "title": "PMC Administrative Ward Offices (DataMeet Pune)",
            "dept": "Pune Municipal Corporation / DataMeet",
        },
        # PCMC Electoral Wards (2017 historical) -> PCMC history/2017_electoral!
        {
            "url": "https://raw.githubusercontent.com/datameet/Pune_wards/master/GeoData/pcmc-electoral-wards.geojson",
            "ulb_dir": DATA_INDIA / "maharashtra/districts/pune/municipalities/pimpri-chinchwad-municipal-corporation",
            "name": "Pimpri-Chinchwad Municipal Corporation",
            "local": "पिंपरी-चिंचवड महानगरपालिका",
            "type": "municipal_corporation",
            "district": "Pune",
            "state": "Maharashtra",
            "year": 2017,
            "era": "2017_electoral",
            "ward_system": "electoral",
            "title": "PCMC Electoral Wards 2017 (DataMeet Pune)",
            "dept": "Pimpri-Chinchwad Municipal Corporation / DataMeet",
        },
        # Hyderabad GHMC (150 wards) — major metro missing from LivingAtlas!
        {
            "url": "https://raw.githubusercontent.com/datameet/Municipal_Spatial_Data/master/Hyderabad/GHMC_Wards.geojson",
            "ulb_dir": DATA_INDIA / "telangana/districts/hyderabad/municipalities/greater-hyderabad-municipal-corporation",
            "name": "Greater Hyderabad Municipal Corporation",
            "local": "Greater Hyderabad Municipal Corporation",
            "type": "municipal_corporation",
            "district": "Hyderabad",
            "state": "Telangana",
            "year": 2020,
            "era": None,
            "ward_system": "electoral",
            "title": "GHMC Municipal Wards (DataMeet)",
            "dept": "Greater Hyderabad Municipal Corporation / DataMeet",
        },
    ]

    results = []
    headers = {"User-Agent": USER_AGENT}
    for t in targets:
        try:
            resp = requests.get(t["url"], headers=headers, timeout=30)
            if resp.status_code != 200:
                continue
            gj = resp.json()
            specs = []
            for idx, feat in enumerate(gj.get("features", []), start=1):
                g = make_valid(shape(feat["geometry"])).buffer(0)
                if g.geom_type not in ("Polygon", "MultiPolygon") or g.is_empty:
                    continue
                p = feat.get("properties") or {}
                wname = p.get("Name") or p.get("name") or p.get("WARD_NAME") or p.get("ward_name") or f"Ward {idx:02d}"
                wcode = p.get("wardnum") or p.get("WARD_NO") or p.get("ward_no") or p.get("id") or idx
                wnum = parse_int_ward(wcode, wname, idx)
                specs.append({"geom": _orient_geometry(g), "ward_number": wnum, "ward_name_en": str(wname).strip()})
            rec = write_ulb_dataset(
                ulb_dir=t["ulb_dir"],
                features_spec=specs,
                ulb_name=t["name"],
                ulb_name_local=t["local"],
                ulb_type=t["type"],
                district_title=t["district"],
                state_title=t["state"],
                data_year=t["year"],
                source_title=t["title"],
                source_url=t["url"],
                source_dept=t["dept"],
                era_subdir=t["era"],
                write_kml_and_topo=True,
                ward_system=t["ward_system"],
            )
            if rec:
                results.append(rec)
        except Exception as exc:
            results.append({"error": str(exc), "ulb": t["name"]})
    return results


def main() -> None:
    print("1/3 Ingesting Maharashtra ULBs from MoHUA SBM_Wards...")
    mh_sbm = ingest_maharashtra_sbm()
    ok_mh = [r for r in mh_sbm if not r.get("skipped")]
    skip_mh = [r for r in mh_sbm if r.get("skipped")]
    print(f"    Maharashtra SBM ingested: {len(ok_mh)} ULBs (skipped {len(skip_mh)} quality-gated)")

    print("2/3 Ingesting Maharashtra Historical/BMC + 46 Pan-India Corporations from LivingAtlas...")
    la_res = ingest_living_atlas()
    ok_la = [r for r in la_res if not r.get("skipped")]
    print(f"    LivingAtlas ingested: {len(ok_la)} ULB eras")

    print("3/3 Ingesting DataMeet Historical & Metro supplements (Pune Admin, PCMC 2017, Hyderabad GHMC)...")
    dm_res = ingest_datameet_historical_and_metros()
    print(f"    DataMeet ingested: {len([r for r in dm_res if not r.get('error')])} datasets")

    summary = {
        "generated_at": TODAY,
        "maharashtra_sbm_ingested": len(ok_mh),
        "maharashtra_sbm_skipped": len(skip_mh),
        "living_atlas_ingested": len(ok_la),
        "datameet_ingested": len([r for r in dm_res if not r.get("error")]),
        "skipped_details": skip_mh[:25],
    }
    Path("catalog/ingestion_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\nSUMMARY:", json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
