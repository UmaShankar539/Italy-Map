
import json
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
BUILD.mkdir(exist_ok=True)

# Pietralunga pilot area around 43.442341, 12.437942
MIN_LON, MIN_LAT = 12.425, 43.430
MAX_LON, MAX_LAT = 12.451, 43.455

RELEASE = "2026-11-18.0"

PARQUET = (
    f"s3://overturemaps-us-west-2/release/{RELEASE}/"
    "theme=addresses/type=address/*"
)


def normalize(value):
    return " ".join(str(value or "").casefold().split())


def load_existing(path):
    records = []

    if not path.exists():
        return records

    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                feature = json.loads(line)
                lon, lat = feature["geometry"]["coordinates"][:2]
                props = feature.get("properties", {})

                records.append({
                    "lon": float(lon),
                    "lat": float(lat),
                    "number": normalize(props.get("number")),
                    "street": normalize(props.get("street"))
                })
            except Exception:
                continue

    return records


def is_duplicate(lon, lat, number, street, existing):
    # Approximate distance in metres, sufficient for duplicate screening.
    for old in existing:
        if number != old["number"]:
            continue

        same_street = (
            street and old["street"] and street == old["street"]
        )

        dx = (lon - old["lon"]) * 111000
        dy = (lat - old["lat"]) * 111000
        distance = (dx * dx + dy * dy) ** 0.5

        if same_street and distance <= 35:
            return True

        if not street and not old["street"] and distance <= 8:
            return True

    return False


def main():
    output = BUILD / "overture_test.geojsonl"
    stats_file = BUILD / "overture_test_stats.json"

    existing = (
        load_existing(BUILD / "anncsu.geojsonl")
        + load_existing(BUILD / "osm.geojsonl")
    )

    con = duckdb.connect()

    con.execute("INSTALL spatial")
    con.execute("LOAD spatial")
    con.execute("INSTALL httpfs")
    con.execute("LOAD httpfs")
    con.execute("SET s3_region='us-west-2'")

    sql = f"""
        SELECT
            number,
            street,
            unit,
            postcode,
            country,
            ST_X(geometry) AS lon,
            ST_Y(geometry) AS lat,
            CAST(sources AS JSON) AS source_details
        FROM read_parquet(
            '{PARQUET}',
            filename=true,
            hive_partitioning=1
        )
        WHERE country = 'IT'
          AND bbox.xmin <= {MAX_LON}
          AND bbox.xmax >= {MIN_LON}
          AND bbox.ymin <= {MAX_LAT}
          AND bbox.ymax >= {MIN_LAT}
          AND number IS NOT NULL
          AND trim(CAST(number AS VARCHAR)) <> ''
    """

    rows = con.execute(sql).fetchall()

    added = 0
    duplicates = 0

    with output.open("w", encoding="utf-8") as f:
        for row in rows:
            number, street, unit, postcode, country, lon, lat, sources = row

            if lon is None or lat is None:
                continue

            number = str(number).strip()
            street = str(street or "").strip()

            if is_duplicate(
                float(lon),
                float(lat),
                normalize(number),
                normalize(street),
                existing
            ):
                duplicates += 1
                continue

            feature = {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [float(lon), float(lat)]
                },
                "properties": {
                    "source": "OVERTURE",
                    "number": number,
                    "street": street,
                    "unit": str(unit or ""),
                    "postcode": str(postcode or ""),
                    "city": "Pietralunga",
                    "country": str(country or "IT"),
                    "source_details": str(sources or ""),
                    "method": "Overture Maps supplementary address"
                }
            }

            f.write(
                json.dumps(feature, ensure_ascii=False) + "\n"
            )
            added += 1

    stats = {
        "source": "Overture Maps",
        "release": RELEASE,
        "pilot": "Pietralunga",
        "records_found": len(rows),
        "new_records": added,
        "duplicates_skipped": duplicates,
        "bbox": [
            MIN_LON, MIN_LAT, MAX_LON, MAX_LAT
        ],
        "note": (
            "Supplementary addresses. Verify location and source "
            "before treating as official civic numbers."
        )
    }

    stats_file.write_text(
        json.dumps(stats, indent=2),
        encoding="utf-8"
    )

    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
