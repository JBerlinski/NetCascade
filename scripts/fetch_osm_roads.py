"""Download main roads of a Polish voivodeship from OpenStreetMap and build a node/edge network.

Usage (from the repository root, dev environment)::

    uv run python scripts/fetch_osm_roads.py --region "województwo mazowieckie" \
        --out data/osm/mazowieckie_roads.gpkg

Steps
-----
1. Overpass query: ``highway`` in motorway, trunk, primary, secondary (+ their links).
2. Noding: all ways are unioned (``shapely.unary_union``) so that lines are split
   at every shared vertex / crossing; each piece becomes one edge.
3. Nodes: unique endpoints of the pieces (junctions and dead ends).
4. Generalisation: degree-2 nodes (way boundaries that are not junctions) are
   removed and their edges merged, unless ``--no-contract``.
5. Roles: nodes within ``--source-radius`` metres of a city centre (OSM
   ``place=city``) get ``role = source`` (cities as supply / destination hubs
   for the road case study); all other nodes are ``transit``.
6. Output: GeoPackage with layers ``nodes`` and ``edges`` in EPSG:2180,
   plus a ``metadata`` table (query, date, ODbL attribution).

Data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import requests
import shapely
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

OVERPASS_URLS = [
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
HIGHWAY_CLASSES = (
    "motorway|trunk|primary|secondary|motorway_link|trunk_link|primary_link|secondary_link"
)
#: Polish road class per OSM highway tag (used as the network "level")
LEVEL_BY_HIGHWAY = {
    "motorway": "A",
    "motorway_link": "A",
    "trunk": "S",
    "trunk_link": "S",
    "primary": "GP",
    "primary_link": "GP",
    "secondary": "G",
    "secondary_link": "G",
}
LEVEL_ORDER = ["A", "S", "GP", "G"]


def overpass(query: str, cache: Path | None = None) -> dict:
    """Run an Overpass query (with mirror fallback) and optionally cache the JSON."""
    if cache and cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    last = None
    for url in OVERPASS_URLS:
        try:
            print(f"Overpass: {url}")
            r = requests.post(url, data={"data": query}, timeout=900)
            r.raise_for_status()
            data = r.json()
            if cache:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(data), encoding="utf-8")
            return data
        except Exception as exc:  # noqa: BLE001
            last = exc
            print(f"  nieudane: {exc}")
            time.sleep(5)
    raise SystemExit(f"Overpass nie odpowiada: {last}")


def roads_query(region: str) -> str:
    """Overpass QL for main roads inside an admin_level=4 area."""
    return f"""[out:json][timeout:600];
area["boundary"="administrative"]["admin_level"="4"]["name"="{region}"]->.a;
(way["highway"~"^({HIGHWAY_CLASSES})$"](area.a););
out tags geom;"""


def cities_query(region: str) -> str:
    """Overpass QL for city centres inside the area."""
    return f"""[out:json][timeout:300];
area["boundary"="administrative"]["admin_level"="4"]["name"="{region}"]->.a;
(node["place"="city"](area.a););
out;"""


def ways_to_gdf(data: dict) -> gpd.GeoDataFrame:
    """Convert Overpass ``out geom`` ways to a line GeoDataFrame (EPSG:4326)."""
    rows = []
    for el in data["elements"]:
        if el.get("type") != "way" or len(el.get("geometry", [])) < 2:
            continue
        tags = el.get("tags", {})
        rows.append(
            {
                "osm_id": el["id"],
                "highway": tags.get("highway"),
                "ref": tags.get("ref"),
                "name": tags.get("name"),
                "lanes": tags.get("lanes"),
                "maxspeed": tags.get("maxspeed"),
                "oneway": tags.get("oneway"),
                "geometry": LineString([(p["lon"], p["lat"]) for p in el["geometry"]]),
            }
        )
    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326")


def node_network(
    ways: gpd.GeoDataFrame, crs: str = "EPSG:2180"
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Split ways at shared vertices and derive nodes from piece endpoints."""
    ways = ways.to_crs(crs)
    # unary_union nodes the line work: pieces end at every junction
    merged = unary_union(ways.geometry.values)
    pieces = [
        g
        for g in getattr(merged, "geoms", [merged])
        if g.geom_type == "LineString" and g.length > 0
    ]
    # carry attributes from the original way that overlaps each piece the most (midpoint lookup)
    tree = shapely.STRtree(ways.geometry.values)
    mids = [p.interpolate(0.5, normalized=True) for p in pieces]
    nearest = tree.nearest(mids)
    src = ways.iloc[nearest].reset_index(drop=True)

    coords_to_id: dict[tuple[float, float], str] = {}

    def node_id(pt: tuple[float, float]) -> str:
        key = (round(pt[0], 2), round(pt[1], 2))
        if key not in coords_to_id:
            coords_to_id[key] = f"N{len(coords_to_id) + 1:06d}"
        return coords_to_id[key]

    edge_rows = []
    for i, piece in enumerate(pieces):
        a, b = node_id(piece.coords[0]), node_id(piece.coords[-1])
        edge_rows.append(
            {
                "edge_id": f"E{i + 1:06d}",
                "from_node": a,
                "to_node": b,
                "level": LEVEL_BY_HIGHWAY.get(src.loc[i, "highway"], "G"),
                "highway": src.loc[i, "highway"],
                "ref": src.loc[i, "ref"],
                "name": src.loc[i, "name"],
                "osm_id": int(src.loc[i, "osm_id"]),
                "length_m": float(piece.length),
                "geometry": piece,
            }
        )
    edges = gpd.GeoDataFrame(edge_rows, geometry="geometry", crs=crs)
    node_rows = [{"node_id": nid, "geometry": Point(xy)} for xy, nid in coords_to_id.items()]
    nodes = gpd.GeoDataFrame(node_rows, geometry="geometry", crs=crs)
    # node level = most important class among touching edges
    lvl = pd.concat(
        [
            edges[["from_node", "level"]].rename(columns={"from_node": "node_id"}),
            edges[["to_node", "level"]].rename(columns={"to_node": "node_id"}),
        ]
    )
    lvl["rank"] = lvl["level"].map(LEVEL_ORDER.index)
    best = lvl.sort_values("rank").drop_duplicates("node_id").set_index("node_id")["level"]
    nodes["level"] = nodes["node_id"].map(best)
    nodes["degree"] = nodes["node_id"].map(lvl["node_id"].value_counts()).fillna(0).astype(int)
    return nodes, edges


def contract_pass_through_nodes(
    nodes: gpd.GeoDataFrame, edges: gpd.GeoDataFrame, keep: set[str] | None = None
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Merge consecutive edges through degree-2 nodes (topological generalisation).

    OSM ways are split wherever tags change, so most endpoints are not junctions.
    A node with exactly two edges that is not in ``keep`` is removed and its two
    edges are merged into one line; attributes come from the longer piece.
    """
    import networkx as nx
    from shapely.ops import linemerge

    keep = keep or set()
    g = nx.MultiGraph()
    g.add_nodes_from(nodes["node_id"])
    for row in edges.itertuples(index=False):
        g.add_edge(row.from_node, row.to_node, key=row.edge_id)
    geom = dict(zip(edges["edge_id"], edges["geometry"], strict=False))
    attrs = edges.set_index("edge_id").drop(columns="geometry").to_dict("index")
    removed_nodes: set[str] = set()
    counter = 0
    for n in list(g.nodes):
        if n in keep or g.degree(n) != 2:
            continue
        inc = list(g.edges(n, keys=True))
        if len(inc) != 2:
            continue
        (u1, v1, k1), (u2, v2, k2) = inc
        a = v1 if u1 == n else u1
        b = v2 if u2 == n else u2
        if a == b or a == n or b == n:
            continue  # loop or parallel pair: keep the node
        merged = linemerge([geom[k1], geom[k2]])
        if merged.geom_type != "LineString":
            continue
        counter += 1
        new_key = f"M{counter:06d}"
        base = attrs[k1] if geom[k1].length >= geom[k2].length else attrs[k2]
        attrs[new_key] = {**base, "from_node": a, "to_node": b, "length_m": float(merged.length)}
        geom[new_key] = merged
        g.remove_edge(u1, v1, key=k1)
        g.remove_edge(u2, v2, key=k2)
        g.remove_node(n)
        g.add_edge(a, b, key=new_key)
        removed_nodes.add(n)
    rows = []
    for u, v, k in g.edges(keys=True):
        rec = {
            "edge_id": k,
            **{c: val for c, val in attrs[k].items() if c not in ("from_node", "to_node")},
        }
        rec["from_node"], rec["to_node"] = u, v
        rec["geometry"] = geom[k]
        rows.append(rec)
    new_edges = gpd.GeoDataFrame(rows, geometry="geometry", crs=edges.crs)
    new_edges["edge_id"] = [f"E{i + 1:06d}" for i in range(len(new_edges))]
    new_nodes = nodes[~nodes["node_id"].isin(removed_nodes)].copy()
    deg = pd.concat([new_edges["from_node"], new_edges["to_node"]]).value_counts()
    new_nodes["degree"] = new_nodes["node_id"].map(deg).fillna(0).astype(int)
    return new_nodes.reset_index(drop=True), new_edges


def assign_sources(nodes: gpd.GeoDataFrame, cities: dict, radius_m: float) -> gpd.GeoDataFrame:
    """Mark nodes near city centres as ``source``; others ``transit``."""
    pts = [
        {
            "name": el.get("tags", {}).get("name"),
            "population": el.get("tags", {}).get("population"),
            "geometry": Point(el["lon"], el["lat"]),
        }
        for el in cities["elements"]
        if el.get("type") == "node"
    ]
    city_gdf = gpd.GeoDataFrame(pts, geometry="geometry", crs="EPSG:4326").to_crs(nodes.crs)
    nodes = nodes.copy()
    nodes["role"] = "transit"
    nodes["name"] = ""
    tree = shapely.STRtree(nodes.geometry.values)
    for _, c in city_gdf.iterrows():
        idx = tree.query(c.geometry.buffer(radius_m))
        if len(idx) == 0:
            idx = [tree.nearest(c.geometry)]
        # the best-connected node near the centre represents the city
        sub = nodes.iloc[idx]
        best = sub["degree"].idxmax()
        nodes.loc[best, "role"] = "source"
        nodes.loc[best, "name"] = c["name"] or ""
    return nodes


def main() -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--region", default="województwo mazowieckie")
    ap.add_argument("--out", type=Path, default=Path("data/osm/mazowieckie_roads.gpkg"))
    ap.add_argument(
        "--cache",
        type=Path,
        default=Path("data/cache/osm"),
        help="folder na surowe odpowiedzi Overpass",
    )
    ap.add_argument(
        "--source-radius", type=float, default=1500.0, help="promień [m] wokół centrum miasta"
    )
    ap.add_argument("--crs", default="EPSG:2180")
    ap.add_argument(
        "--no-contract", action="store_true", help="nie scalaj odcinków przez węzły stopnia 2"
    )
    args = ap.parse_args()

    slug = args.region.replace("województwo ", "").replace(" ", "_")
    roads = overpass(roads_query(args.region), args.cache / f"{slug}_roads.json")
    cities = overpass(cities_query(args.region), args.cache / f"{slug}_cities.json")
    ways = ways_to_gdf(roads)
    print(f"dróg (ways): {len(ways)}")
    nodes, edges = node_network(ways, args.crs)
    nodes = assign_sources(nodes, cities, args.source_radius)
    if not args.no_contract:
        n_before = len(nodes)
        nodes, edges = contract_pass_through_nodes(
            nodes, edges, keep=set(nodes.loc[nodes["role"] == "source", "node_id"])
        )
        print(f"generalizacja: usunięto {n_before - len(nodes)} węzłów stopnia 2")
    print(
        f"węzły: {len(nodes)} (źródła: {(nodes['role'] == 'source').sum()}), krawędzie: {len(edges)}, długość: {edges['length_m'].sum() / 1000:,.0f} km"
    )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.out.exists():
        args.out.unlink()
    nodes.to_file(args.out, layer="nodes", driver="GPKG")
    edges.to_file(args.out, layer="edges", driver="GPKG")
    meta = {
        "source": "OpenStreetMap",
        "license": "ODbL 1.0, © OpenStreetMap contributors, https://www.openstreetmap.org/copyright",
        "downloaded": datetime.now().isoformat(timespec="seconds"),
        "region": args.region,
        "highway_classes": HIGHWAY_CLASSES,
        "crs": args.crs,
        "n_ways": int(len(ways)),
        "n_nodes": int(len(nodes)),
        "n_edges": int(len(edges)),
        "source_radius_m": args.source_radius,
        "pass_through_nodes_contracted": not args.no_contract,
    }
    pyogrio.write_dataframe(
        pd.DataFrame(
            {"key": list(meta), "value": [json.dumps(v, ensure_ascii=False) for v in meta.values()]}
        ),
        str(args.out),
        layer="metadata",
        driver="GPKG",
        append=True,
    )
    print(f"zapisano {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
