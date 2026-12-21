"""Unified CLI for BhugolForge: digitize, fuse, benchmark, export, split."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .export import export_all_formats
from .pipeline import digitize_city_map, fuse_individual_ward_maps
from .quality import benchmark_against_gold


def _parse_bbox(raw: str) -> tuple[float, float, float, float]:
    parts = [float(x.strip()) for x in raw.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("bbox must be 'min_lon,min_lat,max_lon,max_lat'")
    return (parts[0], parts[1], parts[2], parts[3])


def main() -> None:
    parser = argparse.ArgumentParser(prog="bhugol_forge", description="BhugolForge — Zero-QGIS Raster/PDF to Geodata Engine")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # 1. digitize
    p_dig = sub.add_parser("digitize", help="Digitize a full-city ward map (PDF/JPG/PNG)")
    p_dig.add_argument("source", help="Path to PDF or raster map")
    p_dig.add_argument("--bbox", required=True, type=_parse_bbox, help="City bbox: min_lon,min_lat,max_lon,max_lat")
    p_dig.add_argument("--name", required=True, help="Municipality English name")
    p_dig.add_argument("--name-local", default="", help="Municipality local/Marathi name")
    p_dig.add_argument("--district", required=True)
    p_dig.add_argument("--state", default="Maharashtra")
    p_dig.add_argument("--year", type=int, default=2025)
    p_dig.add_argument("--expected-wards", type=int, default=None)
    p_dig.add_argument("--color", default="auto_red")
    p_dig.add_argument("--source-url", default="")
    p_dig.add_argument("--no-osm", action="store_true", help="Skip OSM road/river conflation")
    p_dig.add_argument("--out", required=True, help="Output directory")

    # 2. fuse
    p_fuse = sub.add_parser("fuse", help="Digitize & fuse a folder of individual ward images (e.g. Parbhani Ward 01..16)")
    p_fuse.add_argument("folder", help="Directory containing ward map images")
    p_fuse.add_argument("--glob", default="*Ward*.jpg", help="Glob pattern for ward images")
    p_fuse.add_argument("--bbox", required=True, type=_parse_bbox)
    p_fuse.add_argument("--name", required=True)
    p_fuse.add_argument("--name-local", default="")
    p_fuse.add_argument("--district", required=True)
    p_fuse.add_argument("--state", default="Maharashtra")
    p_fuse.add_argument("--year", type=int, default=2025)
    p_fuse.add_argument("--source-url", default="")
    p_fuse.add_argument("--no-osm", action="store_true")
    p_fuse.add_argument("--out", required=True)

    # 3. benchmark
    p_bm = sub.add_parser("benchmark", help="Evaluate predicted GeoJSON against a verified gold GeoJSON")
    p_bm.add_argument("--gold", required=True)
    p_bm.add_argument("--pred", required=True)

    # 4. export
    p_exp = sub.add_parser("export", help="Convert any GeoJSON into GeoJSON + KML + Shapefile ZIP + TopoJSON + Boundary")
    p_exp.add_argument("geojson", help="Input wards.geojson")
    p_exp.add_argument("--out", required=True)

    # 5. split
    p_spl = sub.add_parser("split", help="On-demand split combined wards.geojson into individual ward-XX folders")
    p_spl.add_argument("geojson", help="Input combined wards.geojson")
    p_spl.add_argument("--out", required=True)

    args = parser.parse_args()

    if args.cmd == "digitize":
        rep = digitize_city_map(
            source_path=args.source,
            city_bbox_lonlat=args.bbox,
            municipality_name_en=args.name,
            municipality_name_local=args.name_local or args.name,
            district=args.district,
            state=args.state,
            data_year=args.year,
            output_dir=args.out,
            source_url=args.source_url,
            expected_wards=args.expected_wards,
            target_color=args.color,
            enable_osm_conflation=not args.no_osm,
        )
        print(json.dumps(rep, indent=2, ensure_ascii=False))

    elif args.cmd == "fuse":
        imgs = sorted(Path(args.folder).glob(args.glob))
        if not imgs:
            raise SystemExit(f"No images matching {args.glob} in {args.folder}")
        rep = fuse_individual_ward_maps(
            ward_image_paths=imgs,
            city_bbox_lonlat=args.bbox,
            municipality_name_en=args.name,
            municipality_name_local=args.name_local or args.name,
            district=args.district,
            state=args.state,
            data_year=args.year,
            output_dir=args.out,
            source_url=args.source_url,
            enable_osm_conflation=not args.no_osm,
        )
        print(json.dumps(rep, indent=2, ensure_ascii=False))

    elif args.cmd == "benchmark":
        res = benchmark_against_gold(args.gold, args.pred)
        print(json.dumps(res, indent=2))

    elif args.cmd == "export":
        fc = json.loads(Path(args.geojson).read_text(encoding="utf-8"))
        written = export_all_formats(fc, Path(args.out))
        print(json.dumps(written, indent=2))

    elif args.cmd == "split":
        fc = json.loads(Path(args.geojson).read_text(encoding="utf-8"))
        out_root = Path(args.out)
        for idx, feat in enumerate(fc.get("features", []), start=1):
            wnum = int(feat.get("properties", {}).get("ward_number", idx))
            wstr = str(wnum).zfill(2)
            wdir = out_root / f"ward-{wstr}"
            wdir.mkdir(parents=True, exist_ok=True)
            single_fc = {"type": "FeatureCollection", "features": [feat]}
            (wdir / f"ward-{wstr}.geojson").write_text(json.dumps(single_fc, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Split {len(fc.get('features', []))} wards into {out_root}")


if __name__ == "__main__":
    main()
