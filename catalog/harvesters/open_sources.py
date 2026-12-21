"""Multi-Source Official & Open Vector Discovery Engine (OpenCity CKAN, DataMeet, GitHub, Wayback CDX)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import requests

from bhugol_forge.config import USER_AGENT

HEADERS = {"User-Agent": USER_AGENT}


def search_opencity_wards(query: str = "ward", rows: int = 100) -> list[dict[str, Any]]:
    """Query OpenCity.in CKAN API for municipal ward KML/GeoJSON/Shapefile/PDF resources."""
    url = "https://data.opencity.in/api/3/action/package_search"
    resp = requests.get(url, params={"q": query, "rows": rows}, headers=HEADERS, timeout=25)
    resp.raise_for_status()
    data = resp.json()
    results = []
    for pkg in data.get("result", {}).get("results", []):
        geo_res = []
        for r in pkg.get("resources", []):
            fmt = (r.get("format") or "").upper()
            rurl = r.get("url") or ""
            if any(ext in fmt for ext in ("GEOJSON", "KML", "KMZ", "SHP", "ZIP", "PDF", "JSON")) or any(
                rurl.lower().endswith(ext) for ext in (".geojson", ".kml", ".kmz", ".shp", ".zip", ".pdf")
            ):
                geo_res.append({
                    "name": r.get("name"),
                    "format": fmt,
                    "url": rurl,
                    "last_modified": r.get("last_modified") or r.get("created"),
                })
        if geo_res:
            results.append({
                "id": pkg.get("name"),
                "title": pkg.get("title"),
                "organization": (pkg.get("organization") or {}).get("title"),
                "notes": (pkg.get("notes") or "")[:240],
                "resources": geo_res,
            })
    return results


def list_github_repo_tree(owner_repo: str, branch: str = "master") -> list[dict[str, Any]]:
    """List geospatial files in a public GitHub open-data repo (DataMeet, OpenDataKerala, etc.)."""
    for br in (branch, "main", "master"):
        url = f"https://api.github.com/repos/{owner_repo}/git/trees/{br}?recursive=1"
        resp = requests.get(url, headers=HEADERS, timeout=25)
        if resp.status_code == 200:
            tree = resp.json().get("tree", [])
            return [
                {
                    "path": item["path"],
                    "size": item.get("size", 0),
                    "raw_url": f"https://raw.githubusercontent.com/{owner_repo}/{br}/{item['path']}",
                }
                for item in tree
                if item.get("type") == "blob"
                and any(item["path"].lower().endswith(ext) for ext in (".geojson", ".json", ".kml", ".kmz", ".shp", ".zip", ".gpkg", ".csv"))
            ]
    return []


def list_github_releases(owner_repo: str) -> list[dict[str, Any]]:
    """List release assets (e.g. ramSeraph/indian_admin_boundaries SBM_Wards / ULB_Wards)."""
    url = f"https://api.github.com/repos/{owner_repo}/releases"
    resp = requests.get(url, headers=HEADERS, timeout=25)
    if resp.status_code != 200:
        return []
    out = []
    for rel in resp.json():
        assets = [
            {
                "name": a["name"],
                "size": a.get("size", 0),
                "url": a["browser_download_url"],
                "updated_at": a.get("updated_at"),
            }
            for a in rel.get("assets", [])
        ]
        out.append({"tag": rel.get("tag_name"), "name": rel.get("name"), "assets": assets})
    return out


def query_wayback_historical_maps(domain: str, limit: int = 50) -> list[dict[str, Any]]:
    """Query Internet Archive Wayback Machine CDX API for historical ward/prabhag PDFs & KMLs (2007-2025)."""
    clean_dom = re.sub(r"^https?://", "", domain).strip("/")
    url = "https://web.archive.org/cdx/search/cdx"
    params = {
        "url": f"{clean_dom}/*",
        "output": "json",
        "fl": "timestamp,original,mimetype,statuscode,length",
        "filter": ["statuscode:200", r"original:.*(ward|prabhag|rachana|delimitation|election|map).*\.(pdf|kml|kmz|geojson|jpg|jpeg)$"],
        "collapse": "urlkey",
        "limit": limit,
    }
    try:
        resp = requests.get(url, params=params, headers=HEADERS, timeout=30)
        if resp.status_code != 200:
            return []
        rows = resp.json()
        if len(rows) <= 1:
            return []
        out = []
        for ts, orig, mime, status, length in rows[1:]:
            out.append({
                "timestamp": ts,
                "year": int(ts[:4]),
                "original_url": orig,
                "wayback_url": f"https://web.archive.org/web/{ts}id_/{orig}",
                "mimetype": mime,
                "length": int(length) if str(length).isdigit() else 0,
            })
        return out
    except Exception:
        return []
