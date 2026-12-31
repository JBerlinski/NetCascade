"""Download the raw high-voltage power network of a Polish voivodeship from OpenStreetMap.

No hand corrections: the point is to see how much of the cleaning the plugin itself
does (snapping, joining line ends, un-noded T-junctions, OSM check of dead ends).

Usage (repository root, dev environment)::

    uv run python scripts/fetch_osm_power.py --region "województwo zachodniopomorskie" \
        --out data/osm/zachodniopomorskie_power_raw.gpkg

Steps
-----
1. Overpass: the voivodeship boundary, ``power=line|cable`` ways, ``power=substation``
   and ``power=plant`` objects inside it.
2. Lines with at least one voltage ≥ ``--min-voltage`` (default 110 kV) are kept and
   clipped to the voivodeship polygon (the cut points become boundary nodes in the plugin).
3. Stations: substations and plants as points (area objects → centroid). Substations
   are kept only if they carry a voltage ≥ the threshold or lie within 100 m of a kept
   line (otherwise thousands of MV/LV transformer kiosks would be loaded).
   ``role = source`` for ``power=plant`` with output ≥ ``--min-plant-mw`` (tag
   ``plant:output:electricity``; default ``MIN_SOURCE_PLANT_MW`` = 10 MW from
   ``netcascade/core/profiles.py`` – the same threshold the OSM check of the plugin uses);
   a plant without that tag counts as 0 MW (not a source; printed); everything else
   ``transit``.
4. Output: GeoPackage, EPSG:2180, layers ``nodes`` (stations as points), ``edges`` (lines),
   ``plant_areas`` (outlines of the kept ``power=plant`` objects mapped as areas, same
   ``node_id``; the plugin aggregates objects in a buffer around a source plant),
   ``region`` (the voivodeship polygon the lines were clipped to; the plugin takes boundary
   nodes from it – a dead end on this line is a boundary node) and ``metadata``
   (query, thresholds, download time, Overpass server, OSM data timestamp).

``--only-region`` adds just the ``region`` layer to an existing file (from the cache, or by
downloading only the boundary relation), without touching ``nodes``, ``edges`` or
``plant_areas``, and checks that every point where the lines were cut lies on that boundary
(:func:`cut_points`; prints the largest distance and stops with an error above
``--max-cut-distance``, default 0.1 m = the plugin's ``BOUNDARY_TOLERANCE_M`` – then the boundary
in OSM changed since the download).

Another area: ``--admin-level`` (default 4 = voivodeship) selects the level of the
``boundary=administrative`` relation named ``--region``, e.g. the whole of Poland::

    uv run python scripts/fetch_osm_power.py --region "Polska" --admin-level 2 \
        --timeout 1800 --maxsize 2147483648 --out data/osm/polska_power_raw.gpkg

``--timeout`` and ``--maxsize`` go into the Overpass query settings (defaults: 600 s and the
server default, i.e. the same query text as for the 26.10.2026 voivodeship data).

Data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import requests
import shapely
from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.ops import linemerge, polygonize, unary_union

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from netcascade.core.builder import BOUNDARY_TOLERANCE_M  # noqa: E402
from netcascade.core.profiles import MIN_SOURCE_PLANT_MW, plant_output_mw  # noqa: E402

OVERPASS_URLS = [
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]


def post_with_heartbeat(url: str, query: str) -> requests.Response:
    """POST to Overpass in a thread and show the waiting time every second."""
    box: dict = {}

    def run() -> None:
        try:
            box["r"] = requests.post(
                url,
                data={"data": query},
                timeout=1900,
                headers={"User-Agent": "NetCascade"},
            )
        except Exception as exc:  # noqa: BLE001
            box["e"] = exc

    t = threading.Thread(target=run, daemon=True)
    t0 = time.time()
    t.start()
    while t.is_alive():
        t.join(1)
        print(f"\r   czekam na serwer: {time.time() - t0:5.0f} s", end="", flush=True)
    print()
    if "e" in box:
        raise box["e"]
    return box["r"]


VOIVODESHIPS = [
    "dolnośląskie", "kujawsko-pomorskie", "lubelskie", "lubuskie", "łódzkie", "małopolskie",
    "mazowieckie", "opolskie", "podkarpackie", "podlaskie", "pomorskie", "śląskie",
    "świętokrzyskie", "warmińsko-mazurskie", "wielkopolskie", "zachodniopomorskie",
]  # fmt: skip


def bar(done: int, total: int, width: int = 30) -> str:
    """Text progress bar like [#########.....]  9/16."""
    n = round(width * done / total) if total else width
    return f"[{'#' * n}{'.' * (width - n)}] {done:>2}/{total}"


# a number >= 110000 anywhere in the voltage tag (same rule as max_voltage() >= 110 kV)
VOLTAGE_GE_110KV = "(^|[^0-9])(1[1-9][0-9]{4}|[2-9][0-9]{5}|[1-9][0-9]{6,})([^0-9]|$)"


def power_query(
    timeout: int, maxsize: int | None, level: str, name: str, hv_only: bool = False
) -> str:
    """Overpass query for power lines, substations and plants inside one admin area.

    ``hv_only``: ask only for lines with a voltage >= 110 kV (the script drops the others
    anyway; a much smaller answer for the busy public servers). Not used for the 26.10 data.
    """
    vfilt = f'["voltage"~"{VOLTAGE_GE_110KV}"]' if hv_only else ""
    return (
        f"[out:json][timeout:{timeout}]"
        + (f"[maxsize:{maxsize}]" if maxsize else "")
        + f';area["boundary"="administrative"]["admin_level"="{level}"]'
        f'["name"="{name}"]->.a;'
        f'(way["power"~"^(line|cable)$"]{vfilt}(area.a);'
        'nwr["power"~"^(substation|plant)$"](area.a););out tags geom;'
    )


def fetch_by_voivodeship(args: argparse.Namespace) -> tuple[dict, str, str]:
    """Download the power data voivodeship by voivodeship (cached each), merge without duplicates.

    A line crossing a voivodeship border comes back from both queries whole; it is kept once.
    Re-running the script skips the voivodeships already in the cache (resume after an error).
    """
    merged: dict[tuple[str, int], dict] = {}
    servers, stamps = [], []
    t_all = time.time()
    for i, v in enumerate(VOIVODESHIPS):
        name = f"województwo {v}"
        print(f"\n{bar(i, len(VOIVODESHIPS))}  {name}")
        slug_v = re.sub(r"\W+", "_", name.lower()).strip("_")
        t0 = time.time()
        data, server = overpass(
            power_query(args.timeout, args.maxsize, "4", name, hv_only=True),
            args.cache / f"{slug_v}_power.json",
            min_elements=100,  # every voivodeship has far more; 0 = a broken answer
            rounds=8,
        )
        new = 0
        for e in data["elements"]:
            key = (e["type"], e["id"])
            if key not in merged:
                merged[key] = e
                new += 1
        servers.append(f"{v}: {server}")
        stamps.append(data.get("osm3s", {}).get("timestamp_osm_base", ""))
        print(
            f"   OK: {len(data['elements'])} elementów ({new} nowych), {time.time() - t0:.0f} s; "
            f"razem {len(merged)}, od startu {(time.time() - t_all) / 60:.1f} min"
        )
        if not server.startswith("cache:"):
            time.sleep(3)  # be polite to the public Overpass servers
    print(f"\n{bar(len(VOIVODESHIPS), len(VOIVODESHIPS))}  wszystkie województwa pobrane")
    q = "16 zapytań po województwach (admin_level=4), np.: " + power_query(
        args.timeout, args.maxsize, "4", "województwo zachodniopomorskie", hv_only=True
    )
    data = {
        "elements": list(merged.values()),
        "osm3s": {"timestamp_osm_base": f"{min(stamps)} .. {max(stamps)}"},
    }
    return data, "; ".join(servers), q


def check_response(data: dict, min_elements: int) -> None:
    """Reject an incomplete Overpass answer (timeout or out of memory reported in ``remark``)."""
    if "elements" not in data:
        raise ValueError("odpowiedź bez 'elements'")
    remark = data.get("remark", "")
    if "error" in remark.lower() or "timed out" in remark.lower():
        raise ValueError(f"serwer przerwał zapytanie: {remark[:150]}")
    if len(data["elements"]) < min_elements:
        raise ValueError(f"za mało elementów ({len(data['elements'])}) - odpowiedź niepełna")


def overpass(
    query: str, cache: Path | None = None, min_elements: int = 0, rounds: int = 1
) -> tuple[dict, str]:
    """Run an Overpass query with mirror fallback; cache the JSON only when it is valid.

    A cached answer that fails :func:`check_response` (e.g. 0 elements after a server timeout)
    is ignored and downloaded again. ``rounds`` > 1: after all mirrors fail, wait and try them
    all again. Returns the JSON and the server that answered (``cache:<path>`` from the cache).
    """
    if cache and cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        try:
            check_response(data, min_elements)
            return data, f"cache:{cache} ({data.get('_overpass_server', '?')})"
        except ValueError as exc:
            print(f"   plik w cache odrzucony ({exc}) - pobieram ponownie")
    last: Exception | None = None
    for rnd in range(rounds):
        if rnd:
            pause = min(60 * rnd, 300)
            print(f"   wszystkie serwery zawiodły - runda {rnd + 1}/{rounds} za {pause} s")
            time.sleep(pause)
        for url in OVERPASS_URLS:
            try:
                print(f"Overpass: {url}")
                r = post_with_heartbeat(url, query)
                r.raise_for_status()
                data = r.json()
                check_response(data, min_elements)
                if cache:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(
                        json.dumps({**data, "_overpass_server": url}), encoding="utf-8"
                    )
                return data, url
            except Exception as exc:  # noqa: BLE001
                last = exc
                print(f"  błąd: {str(exc)[:160]}")
                time.sleep(5)
    raise RuntimeError(
        f"Overpass niedostępny: {last}. Puść tę samą komendę jeszcze raz - "
        "pobrane województwa są w cache."
    )


def max_voltage(tag: str | None) -> int:
    """Highest voltage in an OSM ``voltage`` tag like ``110000;15000`` (0 if missing)."""
    vals = [int(v) for v in re.findall(r"\d+", tag or "") if int(v) >= 1000]
    return max(vals, default=0)


def plant_mw(tags: dict) -> float:
    """Electrical output of a plant in MW (0 if unknown) – ``profiles.plant_output_mw``."""
    return plant_output_mw(tags) or 0.0


def region_polygon(data: dict) -> Polygon:
    """Polygon of the boundary relation (outer ways polygonized)."""
    rel = next(e for e in data["elements"] if e["type"] == "relation")
    lines = [
        LineString([(g["lon"], g["lat"]) for g in m["geometry"]])
        for m in rel["members"]
        if m["type"] == "way" and m.get("role") in ("outer", "") and m.get("geometry")
    ]
    polys = list(polygonize(linemerge(lines)))
    return max(polys, key=lambda p: p.area)


def cut_points(edges: gpd.GeoDataFrame) -> list[tuple[str, tuple[float, float]]]:
    """Line ends made by clipping to the region (EPSG:2180 layer ``edges``), found without the region.

    Every vertex of an OSM way has coordinates rounded to 1e-7 degree; a point made by
    ``geom.intersection(region)`` almost never has. So a line end whose WGS84 coordinates are
    not on the 1e-7 grid (within 2 % of a step, ~0.2 mm) is a cut point. Independent of the
    region polygon, so it can be used to check that polygon (``--only-region``).
    """
    from pyproj import Transformer

    tr = Transformer.from_crs(edges.crs, "EPSG:4326", always_xy=True)

    def on_grid(x: float, y: float) -> bool:
        lon, lat = tr.transform(x, y)
        return all(abs(v * 1e7 - round(v * 1e7)) < 0.02 for v in (lon, lat))

    out = []
    for eid, geom in zip(edges["edge_id"], edges.geometry, strict=False):
        coords = list(geom.coords)
        for c in (coords[0], coords[-1]):
            if not on_grid(*c):
                out.append((str(eid), (c[0], c[1])))
    return out


def write_region(out: Path, region: Polygon, server: str, osm_base: str) -> gpd.GeoDataFrame:
    """Write the region polygon as layer ``region`` (EPSG:2180) into ``out``; return it."""
    layer = gpd.GeoDataFrame(
        [{"name": "region", "osm_base": osm_base, "overpass_server": server}],
        geometry=[region],
        crs="EPSG:4326",
    ).to_crs("EPSG:2180")
    layer.to_file(out, layer="region", driver="GPKG")
    return layer


def add_region_only(args: argparse.Namespace, boundary: dict, server: str) -> None:
    """``--only-region``: add the layer ``region`` to an existing file and check the cut points."""
    if not args.out.exists():
        raise SystemExit(f"brak pliku {args.out}")
    region = region_polygon(boundary)
    osm_base = boundary.get("osm3s", {}).get("timestamp_osm_base", "")
    reg = gpd.GeoSeries([region], crs="EPSG:4326").to_crs("EPSG:2180").iloc[0]
    edges = pyogrio.read_dataframe(args.out, layer="edges")
    cuts = cut_points(edges)
    dist = [reg.exterior.distance(Point(c)) for _, c in cuts]
    worst = max(dist, default=0.0)
    print(f"punkty cięcia linii: {len(cuts)}; największa odległość od granicy: {worst:.3f} m")
    if worst > args.max_cut_distance:
        far = [(e, round(d, 1)) for (e, _), d in zip(cuts, dist, strict=False) if d > 1]
        raise SystemExit(
            f"granica nie zgadza się z punktami cięcia (> {args.max_cut_distance} m): {far[:10]} – "
            "granica w OSM zmieniła się od pobrania danych; warstwa region NIE została zapisana"
        )
    write_region(args.out, region, server, osm_base)
    meta = pyogrio.read_dataframe(args.out, layer="metadata")
    meta = meta[meta["key"] != "region_layer"]
    note = (
        f"added {datetime.now().date().isoformat()} (fetch_osm_power.py --only-region); boundary "
        f"relation from {server}, OSM base {osm_base}; {len(cuts)} cut points of the lines lie on "
        f"it within {worst:.3f} m; nodes, edges and plant_areas unchanged"
    )
    meta = pd.concat([meta, pd.DataFrame([{"key": "region_layer", "value": note}])])
    pyogrio.write_dataframe(meta, args.out, layer="metadata", driver="GPKG")
    print(f"zapisano warstwę region w {args.out}")


def element_geometry(e: dict):
    """Shapely geometry of an Overpass element returned with ``out geom``."""
    if e["type"] == "node":
        return Point(e["lon"], e["lat"])
    if e["type"] == "way":
        pts = [(g["lon"], g["lat"]) for g in e.get("geometry", [])]
        if len(pts) >= 4 and pts[0] == pts[-1]:
            return Polygon(pts)
        return LineString(pts) if len(pts) >= 2 else None
    if e["type"] == "relation":
        parts = [
            LineString([(g["lon"], g["lat"]) for g in m["geometry"]])
            for m in e.get("members", [])
            if m["type"] == "way" and m.get("geometry")
        ]
        polys = list(polygonize(linemerge(parts))) if parts else []
        return unary_union(polys) if polys else None
    return None


def main() -> None:
    """Command-line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--region", default="województwo zachodniopomorskie")
    ap.add_argument("--out", type=Path, default=Path("data/osm/zachodniopomorskie_power_raw.gpkg"))
    ap.add_argument("--min-voltage", type=int, default=110_000)
    ap.add_argument("--min-plant-mw", type=float, default=MIN_SOURCE_PLANT_MW)
    ap.add_argument("--cache", type=Path, default=Path("data/cache"))
    ap.add_argument(
        "--only-region",
        action="store_true",
        help="dołóż samą warstwę region do istniejącego pliku (bez pobierania linii i stacji)",
    )
    ap.add_argument("--max-cut-distance", type=float, default=BOUNDARY_TOLERANCE_M)
    ap.add_argument(
        "--admin-level",
        default="4",
        help="admin_level relacji granicy o nazwie --region (4 = województwo, 2 = Polska)",
    )
    ap.add_argument("--timeout", type=int, default=600, help="[timeout] zapytania Overpass, s")
    ap.add_argument(
        "--po-wojewodztwach",
        action="store_true",
        help="pobierz linie i stacje osobno dla 16 województw i połącz (np. dla całej Polski)",
    )
    ap.add_argument("--maxsize", type=int, default=None, help="[maxsize] zapytania Overpass, B")
    args = ap.parse_args()
    slug = re.sub(r"\W+", "_", args.region.lower()).strip("_")

    lvl = args.admin_level
    print(f"1/4 granica obszaru (admin_level={lvl})")
    b, b_server = overpass(
        f'[out:json][timeout:300];relation["boundary"="administrative"]["admin_level"="{lvl}"]'
        f'["name"="{args.region}"];out geom;',
        args.cache / f"{slug}_boundary.json",
    )
    if args.only_region:
        add_region_only(args, b, b_server)
        return
    region = region_polygon(b)
    shapely.prepare(region)  # many intersects/contains calls for a large area (e.g. Poland)

    print("2/4 linie, stacje, elektrownie")
    if args.po_wojewodztwach:
        data, server, q = fetch_by_voivodeship(args)
    else:
        q = power_query(args.timeout, args.maxsize, lvl, args.region)
        data, server = overpass(q, args.cache / f"{slug}_power.json")
    els = data["elements"]
    print(f"   elementów: {len(els)}")

    # lines
    rows = []
    for e in els:
        t = e.get("tags", {})
        if e["type"] != "way" or t.get("power") not in ("line", "cable"):
            continue
        v = max_voltage(t.get("voltage"))
        if v < args.min_voltage:
            continue
        geom = element_geometry(e)
        if geom is None or geom.geom_type != "LineString":
            continue
        # fast path for a large area: a line wholly inside needs no clipping (same result)
        clipped = geom if region.contains(geom) else geom.intersection(region)
        if clipped.is_empty:
            continue
        parts = list(clipped.geoms) if isinstance(clipped, MultiLineString) else [clipped]
        for k, part in enumerate(p for p in parts if p.geom_type == "LineString"):
            rows.append(
                {
                    "edge_id": f"W{e['id']}" + (f"_{k}" if len(parts) > 1 else ""),
                    "osm_id": e["id"],
                    "name": t.get("name", ""),
                    "voltage": t.get("voltage", ""),
                    "power": t.get("power"),
                    "ref": t.get("ref", ""),
                    "circuits": t.get("circuits", ""),
                    "cables": t.get("cables", ""),
                    "operator": t.get("operator", ""),
                    "geometry": part,
                }
            )
    edges = gpd.GeoDataFrame(rows, crs="EPSG:4326").to_crs("EPSG:2180")
    edges["length_m"] = edges.length.round(1)
    print(
        f"3/4 linie ≥ {args.min_voltage // 1000} kV: {len(edges)}, {edges.length.sum() / 1000:,.0f} km"
    )

    # stations
    srows = []
    for e in els:
        t = e.get("tags", {})
        if t.get("power") not in ("substation", "plant"):
            continue
        geom = element_geometry(e)
        if geom is None:
            continue
        pt = geom if geom.geom_type == "Point" else geom.centroid
        if not region.contains(pt):
            continue
        srows.append(
            {
                "osm_id": f"{e['type']}/{e['id']}",
                "name": t.get("name", ""),
                "power": t.get("power"),
                "voltage": t.get("voltage", ""),
                "substation": t.get("substation", ""),
                "operator": t.get("operator", ""),
                "ref": t.get("ref", ""),
                "plant_mw": round(plant_mw(t), 2),
                "plant_source": t.get("plant:source", ""),
                "_vmax": max_voltage(t.get("voltage")),
                "_no_mw": t.get("power") == "plant" and plant_output_mw(t) is None,
                "_area": geom if geom.geom_type in ("Polygon", "MultiPolygon") else None,
                "geometry": pt,
            }
        )
    st = gpd.GeoDataFrame(srows, crs="EPSG:4326").to_crs("EPSG:2180")
    # stations within 100 m of a kept line: spatial index instead of the distance to the union of
    # all lines (the same rule, but feasible for the whole of Poland)
    near = pd.Series(False, index=st.index)
    if len(edges) and len(st):
        hit, _ = edges.sindex.query(st.geometry, predicate="dwithin", distance=100)
        near.iloc[sorted(set(hit))] = True
    keep = (st["_vmax"] >= args.min_voltage) | near
    st = st[keep].copy()
    st["role"] = "transit"
    big_plant = (st["power"] == "plant") & (st["plant_mw"] >= args.min_plant_mw)
    st.loc[big_plant, "role"] = "source"
    st = st.drop(columns="_vmax").reset_index(drop=True)
    st.insert(0, "node_id", [f"OSM{i + 1:04d}" for i in range(len(st))])
    plants = st[(st["power"] == "plant") & st["_area"].notna()]
    areas = gpd.GeoDataFrame(
        plants[["node_id", "osm_id", "name", "plant_mw", "role"]],
        geometry=gpd.GeoSeries(list(plants["_area"]), crs="EPSG:4326").to_crs("EPSG:2180").values,
        crs="EPSG:2180",
    )
    no_mw = int(st["_no_mw"].sum())
    st = st.drop(columns=["_area", "_no_mw"])
    print(
        f"4/4 stacje: {len(st)} (podstacje {int((st['power'] == 'substation').sum())}, "
        f"elektrownie {int((st['power'] == 'plant').sum())}, źródła {int((st['role'] == 'source').sum())}; "
        f"elektrownie bez tagu mocy – nie są źródłami: {no_mw})"
    )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.out.exists():
        args.out.unlink()
    st.to_file(args.out, layer="nodes", driver="GPKG")
    edges.to_file(args.out, layer="edges", driver="GPKG")
    areas.to_file(args.out, layer="plant_areas", driver="GPKG")
    print(f"   obrysy elektrowni: {len(areas)} (warstwa plant_areas)")
    write_region(args.out, region, b_server, b.get("osm3s", {}).get("timestamp_osm_base", ""))
    print("   granica obszaru: warstwa region")
    meta = pd.DataFrame(
        [
            {"key": "source", "value": "OpenStreetMap via Overpass API"},
            {"key": "attribution", "value": "© OpenStreetMap contributors, ODbL 1.0"},
            {"key": "region", "value": args.region},
            {"key": "query", "value": q},
            {"key": "min_voltage", "value": str(args.min_voltage)},
            {"key": "min_plant_mw", "value": str(args.min_plant_mw)},
            {
                "key": "downloaded",
                "value": datetime.now().isoformat(timespec="seconds"),
            },
            {"key": "overpass_server", "value": server},
            {
                "key": "osm_data_timestamp",
                "value": data.get("osm3s", {}).get("timestamp_osm_base", ""),
            },
            {
                "key": "processing",
                "value": "raw: clipped to region, no hand corrections",
            },
        ]
    )
    pyogrio.write_dataframe(meta, args.out, layer="metadata", driver="GPKG")
    print(f"zapisano {args.out}")


if __name__ == "__main__":
    main()
