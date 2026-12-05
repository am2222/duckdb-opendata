"""Write the home page globe's dots, docs/public/globe/services.json, from an ArcGIS Online harvest.

Each dot is a cell of the grid (CELL degrees) holding the centre of at least one service's extent; its weight is
how many services. Services whose extent spans the whole map (a national layer, or one with no real extent) and
tile services (pictures, no data) are left out. The harvest comes from `opendata arcgis harvest`:

    uv run python docs/scripts/globe_points.py '../arcgis-harvest/*.jsonl'

The file is small enough to commit; run this again when the harvest is refreshed.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import duckdb

CELL = 0.2  # degrees: about 20 km. Every service is counted, in the cell its extent is centred in; a finer grid is 2.4 times the bytes and looks the same on a globe
MAX_SPAN = 5  # degrees: a wider extent is a state or national layer, with no place to put a dot
OUT = Path(__file__).resolve().parent.parent / "public" / "globe" / "services.json"


def main(source: str) -> None:
    con = duckdb.connect()
    read = (
        f"read_parquet('{source}')"
        if source.endswith(".parquet")
        else f"read_json('{source}', columns={{service_url: 'VARCHAR', extent: 'DOUBLE[]', tiles: 'BOOLEAN'}})"
    )
    con.execute(f"""
        CREATE TABLE s AS
        SELECT lower(service_url) AS url, any_value(extent) AS e
        FROM {read}
        WHERE NOT tiles AND len(extent) = 4
          AND extent[3] > extent[1] AND extent[3] - extent[1] < {MAX_SPAN}
          AND extent[4] > extent[2] AND extent[4] - extent[2] < {MAX_SPAN}
        GROUP BY ALL
    """)
    services = con.execute("SELECT count(*) FROM s").fetchone()[0]
    cells = con.execute(f"""
        SELECT round((e[1] + e[3]) / 2 / {CELL})::INT AS x, round((e[2] + e[4]) / 2 / {CELL})::INT AS y, count(*) AS n
        FROM s GROUP BY ALL ORDER BY n DESC
    """).fetchall()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    # flat [x, y, n, x, y, n, ...] in grid cells: a third of the size of GeoJSON
    flat = [v for c in cells for v in c]
    OUT.write_text(json.dumps({"cell": CELL, "services": services, "harvested": date.today().isoformat(), "points": flat}, separators=(",", ":")))
    print(f"{OUT}: {services:,} services in {len(cells):,} cells, {OUT.stat().st_size / 1e3:.0f} kB")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
