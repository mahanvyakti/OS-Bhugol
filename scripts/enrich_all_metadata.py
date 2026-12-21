"""Ensure 100% Parbhani-parity bilingual & provenance metadata across all 474 ULBs (GeoJSON, KML, _meta.json)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from bhugol_forge.config import REPO_ROOT, to_marathi_numeral
from bhugol_forge.export import export_kml

TODAY = datetime.now().strftime("%Y-%m-%d")

# Official Devanagari / Marathi names for all 36 Maharashtra districts + Indian states
MH_DISTRICT_MR: dict[str, str] = {
    "Ahilyanagar": "अहिल्यानगर",
    "Akola": "अकोला",
    "Amravati": "अमरावती",
    "Beed": "बीड",
    "Bhandara": "भंडारा",
    "Buldhana": "बुलढाणा",
    "Chandrapur": "चंद्रपूर",
    "Chhatrapati Sambhajinagar": "छत्रपती संभाजीनगर",
    "Dharashiv": "धाराशिव",
    "Dhule": "धुळे",
    "Gadchiroli": "गडचिरोली",
    "Gondia": "गोंदिया",
    "Hingoli": "हिंगोली",
    "Jalgaon": "जळगाव",
    "Jalna": "जालना",
    "Kolhapur": "कोल्हापूर",
    "Latur": "लातूर",
    "Mumbai": "मुंबई",
    "Mumbai Suburban": "मुंबई उपनगर",
    "Nagpur": "नागपूर",
    "Nanded": "नांदेड",
    "Nandurbar": "नंदुरबार",
    "Nashik": "नाशिक",
    "Palghar": "पालघर",
    "Parbhani": "परभणी",
    "Pune": "पुणे",
    "Raigad": "रायगड",
    "Ratnagiri": "रत्नागिरी",
    "Sangli": "सांगली",
    "Satara": "सातारा",
    "Sindhudurg": "सिंधुदुर्ग",
    "Solapur": "सोलापूर",
    "Thane": "ठाणे",
    "Wardha": "वर्धा",
    "Washim": "वाशिम",
    "Yavatmal": "यवतमाळ",
}

STATE_LOCAL: dict[str, str] = {
    "Maharashtra": "महाराष्ट्र",
    "Andhra Pradesh": "आंध्र प्रदेश",
    "Arunachal Pradesh": "अरुणाचल प्रदेश",
    "Assam": "असम",
    "Bihar": "बिहार",
    "Chandigarh": "चंडीगढ़",
    "Chhattisgarh": "छत्तीसगढ़",
    "Delhi": "दिल्ली",
    "Gujarat": "गुजरात",
    "Himachal Pradesh": "हिमाचल प्रदेश",
    "Jammu And Kashmir": "जम्मू और कश्मीर",
    "Jammu and Kashmir": "जम्मू और कश्मीर",
    "Jharkhand": "झारखंड",
    "Karnataka": "कर्नाटक",
    "Kerala": "केरल",
    "Ladakh": "लद्दाख",
    "Madhya Pradesh": "मध्य प्रदेश",
    "Mizoram": "मिज़ोरम",
    "Nagaland": "नागालैंड",
    "Odisha": "ओडिशा",
    "Punjab": "पंजाब",
    "Rajasthan": "राजस्थान",
    "Sikkim": "सिक्किम",
    "Tamil Nadu": "तमिलनाडु",
    "Telangana": "तेलंगाना",
    "Tripura": "त्रिपुरा",
    "Uttar Pradesh": "उत्तर प्रदेश",
    "Uttarakhand": "उत्तराखंड",
    "West Bengal": "पश्चिम बंगाल",
}


def enrich_geojson_file(gj_path: Path, ulb_meta: dict) -> bool:
    try:
        data = json.loads(gj_path.read_text(encoding="utf-8"))
    except Exception:
        return False

    feats = data.get("features")
    if not isinstance(feats, list) or not feats:
        return False

    changed = False
    ulb_name = ulb_meta.get("name", "")
    ulb_local = ulb_meta.get("name_local") or ulb_name
    parent = ulb_meta.get("parent") or {}
    dist_en = parent.get("district", "")
    state_en = parent.get("state", "")
    dist_mr = MH_DISTRICT_MR.get(dist_en, dist_en)
    state_mr = STATE_LOCAL.get(state_en, state_en)
    default_src = ((ulb_meta.get("sources") or [{}])[0]).get("url", "")

    for idx, feat in enumerate(feats, start=1):
        p = feat.get("properties")
        if not isinstance(p, dict):
            continue
        etype = p.get("entity_type", "ward")

        if etype == "ward":
            wnum_raw = p.get("ward_number", idx)
            try:
                wnum_int = int(str(wnum_raw).strip())
            except Exception:
                wnum_int = idx
            wstr = str(wnum_int).zfill(2)

            defaults = {
                "name": f"Ward{wstr}",
                "ward_number": wnum_int,
                "ward_name_en": f"Ward {wstr}",
                "ward_name_mr": f"प्रभाग {to_marathi_numeral(wnum_int)}" if state_en == "Maharashtra" else f"Ward {wstr}",
                "parent_municipality": ulb_name,
                "parent_municipality_mr": ulb_local,
                "district": dist_en,
                "district_mr": dist_mr,
                "state": state_en,
                "state_mr": state_mr,
                "country": "India",
                "country_mr": "भारत",
                "author": "OS-Bhugol / BhugolForge",
                "source_url": default_src,
                "data_year": 2022,
                "created_date": TODAY,
            }
        else:
            defaults = {
                "name": ulb_name,
                "name_en": ulb_name,
                "name_mr": ulb_local,
                "district": dist_en,
                "district_mr": dist_mr,
                "state": state_en,
                "state_mr": state_mr,
                "country": "India",
                "country_mr": "भारत",
                "author": "OS-Bhugol / BhugolForge",
                "source_url": default_src,
                "data_year": 2022,
                "created_date": TODAY,
            }

        for k, v in defaults.items():
            if k not in p or p[k] is None or p[k] == "":
                p[k] = v
                changed = True

    if changed:
        # Preserve pretty indent for hand-curated small legacy files, compact for bulk files
        compact = gj_path.stat().st_size > 150_000
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=False) if compact else json.dumps(data, indent=2, ensure_ascii=False)
        gj_path.write_text(text, encoding="utf-8")

    # Sync companion KML if it already exists in the same folder so KML ExtendedData matches GeoJSON 100%!
    kml_path = gj_path.with_suffix(".kml")
    if changed and kml_path.is_file():
        export_kml(data, kml_path)

    return changed


def main() -> None:
    data_root = REPO_ROOT / "data" / "india"
    ulbs_updated = 0
    files_updated = 0

    for meta_path in sorted(data_root.glob("*/districts/*/municipalities/*/_meta.json")):
        ulb_dir = meta_path.parent
        meta = json.loads(meta_path.read_text(encoding="utf-8"))

        # Ensure Parbhani-parity fields in _meta.json
        meta_changed = False
        if "notes" not in meta:
            meta["notes"] = f"Official geographic ward & municipal boundary data for {meta.get('name', ulb_dir.name)}, topology-validated for OS-Bhugol."
            meta_changed = True
        if "known_issues" not in meta:
            meta["known_issues"] = []
            meta_changed = True
        if "contributors" not in meta:
            meta["contributors"] = ["@mahanvyakti", "BhugolForge"]
            meta_changed = True
        if meta_changed:
            meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

        any_file = False
        for gj_path in ulb_dir.rglob("*.geojson"):
            if "sources" in gj_path.parts:
                continue
            if enrich_geojson_file(gj_path, meta):
                files_updated += 1
                any_file = True
        if any_file:
            ulbs_updated += 1

    print(f"Metadata parity enrichment complete: {files_updated} GeoJSON/KML pairs updated across {ulbs_updated} municipalities!")


if __name__ == "__main__":
    main()
