"""Audit coverage of all 29 Maharashtra Mahanagarpalikas + Nagarpalikas + Pan-India across official archives."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pyarrow.parquet as pq

from bhugol_forge.config import CACHE_DIR
from catalog.maharashtra_corporations import MAHARASHTRA_29_CORPORATIONS

ARCHIVES_DIR = CACHE_DIR / "official_archives"

CORP_ALIASES: dict[str, list[str]] = {
    "brihanmumbai-municipal-corporation": ["mumbai", "mcgm", "bmc", "greater mumbai"],
    "pune-municipal-corporation": ["pune"],
    "nagpur-municipal-corporation": ["nagpur"],
    "thane-municipal-corporation": ["thane"],
    "pimpri-chinchwad-municipal-corporation": ["pimpri", "pcmc"],
    "nashik-municipal-corporation": ["nashik", "nasik"],
    "kalyan-dombivli-municipal-corporation": ["kalyan", "dombiv"],
    "vasai-virar-city-municipal-corporation": ["vasai", "virar"],
    "navi-mumbai-municipal-corporation": ["navi mumbai"],
    "chhatrapati-sambhajinagar-municipal-corporation": ["aurangabad", "sambhajinagar"],
    "solapur-municipal-corporation": ["solapur", "sholapur"],
    "mira-bhayandar-municipal-corporation": ["mira", "bhayand"],
    "bhiwandi-nizampur-city-municipal-corporation": ["bhiwandi"],
    "amravati-municipal-corporation": ["amravati"],
    "nanded-waghala-city-municipal-corporation": ["nanded"],
    "kolhapur-municipal-corporation": ["kolhapur", "kohlapur", "kmc"],
    "ulhasnagar-municipal-corporation": ["ulhasnagar"],
    "sangli-miraj-kupwad-city-municipal-corporation": ["sangli", "miraj"],
    "malegaon-municipal-corporation": ["malegaon"],
    "jalgaon-city-municipal-corporation": ["jalgaon"],
    "akola-municipal-corporation": ["akola"],
    "latur-city-municipal-corporation": ["latur"],
    "dhule-municipal-corporation": ["dhule"],
    "ahilyanagar-municipal-corporation": ["ahmednagar", "ahmadnagar", "ahilyanagar"],
    "chandrapur-city-municipal-corporation": ["chandrapur"],
    "parbhani-municipal-corporation": ["parbhani"],
    "panvel-municipal-corporation": ["panvel"],
    "ichalkaranji-municipal-corporation": ["ichalkaranji"],
    "jalna-city-municipal-corporation": ["jalna"],
}


def main() -> None:
    sbm_path = ARCHIVES_DIR / "SBM_Wards.parquet"
    la_path = ARCHIVES_DIR / "LivingAtlas_Wards.parquet"

    sbm = pq.read_table(sbm_path, columns=["statename", "districtname", "ulbname", "ulbcode"]).to_pydict()
    sbm_mh: dict[tuple[str, str, str], int] = defaultdict(int)
    for st, dt, ub, uc in zip(sbm["statename"], sbm["districtname"], sbm["ulbname"], sbm["ulbcode"]):
        if st and "maha" in str(st).lower():
            sbm_mh[(str(ub or "").strip(), str(uc or "").strip(), str(dt or "").strip())] += 1

    la = pq.read_table(la_path, columns=["layer"]).to_pydict()
    la_cnt: dict[str, int] = defaultdict(int)
    for layer in la["layer"]:
        la_cnt[str(layer)] += 1

    covered = 0
    rows = []
    for corp in MAHARASHTRA_29_CORPORATIONS:
        slug = corp["slug"]
        kws = CORP_ALIASES[slug]
        sbm_hits = [
            (u, c, n)
            for (u, c, _), n in sbm_mh.items()
            if any(k in u.lower() for k in kws)
            and not (slug == "pune-municipal-corporation" and "pimpri" in u.lower())
            and not (slug == "brihanmumbai-municipal-corporation" and "navi" in u.lower())
            and not (slug == "jalgaon-city-municipal-corporation" and "jamod" in u.lower())
        ]
        sbm_hits.sort(key=lambda x: -x[2])
        la_hits = [
            (l, n)
            for l, n in la_cnt.items()
            if any(k in l.lower() for k in kws)
            and not (slug == "brihanmumbai-municipal-corporation" and "navi" in l.lower())
            and not (slug == "pune-municipal-corporation" and "pimpri" in l.lower())
        ]
        la_hits.sort(key=lambda x: -x[1])
        has_any = bool(sbm_hits or la_hits)
        if has_any:
            covered += 1
        rows.append({"rank": corp["rank"], "slug": slug, "sbm": sbm_hits[:2], "living_atlas": la_hits[:2]})
        print(f"{corp['rank']:2d}. {corp['short_code']:8s} ({corp['name']:46s})  SBM={sbm_hits[:2]}  LA={la_hits[:2]}")

    print(f"\nDIRECT OFFICIAL ARCHIVE COVERAGE: {covered}/29 Maharashtra Municipal Corporations!")
    Path("catalog/mh_29_coverage_audit.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
