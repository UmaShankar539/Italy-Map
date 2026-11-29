
import json
from pathlib import Path

import duckdb

# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
BUILD.mkdir(exist_ok=True)

# Pietralunga test area
# Coordinates: 43.442341, 12.437942

MIN_LON = 12.425
MIN_LAT = 43.430
MAX_LON = 12.451
MAX_LAT = 43.455

RELEASE = "2026-11-18.0"

PARQUET = (
    f"s3://overturemaps-us-west-2/release/{RELEASE}/"
    "theme=addresses/type=address/*"
)


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def normalize(value):
    return " ".join(
        str(value or "").casefold().split()
    )


def load_existing(path):
    records = []

    if not path.exists():
        return records

    with path.open(encoding="utf-8") as file:
        for line in file:
            try:
                feature = json.loads(line)

                coordinates = feature["geometry"]["coordinates"]
                properties = feature.get("properties", {})

                records.append({
                    "lon": float(coordinates[0]),
                    "lat": float(coordinates[1]),
                    "number": normalize(properties.get("number")),
                    "street": normalize(properties.get("street"))
                })

            except (ValueError, KeyError, TypeError):
                continue

    return records


def is_duplicate(lon, lat, number, street, existing):

    for old in existing:

        if number != old["number"]:
            continue

        dx = (lon - old["lon"]) * 111000
        dy = (lat - old["lat"]) * 111000

        distance = (dx * dx + dy * dy) ** 0.5

        same_street = (
            street
            and old["street"]
            and street == old["street"]
        )

        if same_street and distance <= 35:
            return True

        if not street and not old["street"] and distance <= 8:
            return True

    return False


# --------------------------------------------------
# MAIN PROCESS
# --------------------------------------------------

def main():

    output = BUILD / "overture_test.geojsonl"
    stats_file = BUILD / "overture_test_stats.json"

    existing = (
        load_existing(BUILD / "anncsu.geojsonl")
        + load_existing(BUILD / "osm.geojsonl")
    )

    print("Connecting to Overture Maps...")

    con = duckdb.connect()

    con.execute("INSTALL spatial")
    con.execute("LOAD spatial")

    con.execute("INSTALL httpfs")
    con.execute("LOAD httpfs")

    con.execute("SET s3_region='us-west-2'")

    print("Searching Pietralunga address data...")

    sql = f"""
        SELECT
            number,
            street,
            unit,
            postcode,
            country,
            ST_X(geometry) AS lon,
            ST_Y(geometry) AS lat
        FROM read_parquet(
            '{PARQUET}',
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

    print("Records found:", len(rows))

    added = 0
    duplicates = 0

    with output.open("w", encoding="utf-8") as file:

        for row in rows:

            number, street, unit, postcode, country, lon, lat = row

            if lon is None or lat is None:
                continue

            number = str(number).strip()
            street = str(street or "").strip()

            lon = float(lon)
            lat = float(lat)

            if is_duplicate(
                lon,
                lat,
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
                    "coordinates": [lon, lat]
                },
                "properties": {
                    "source": "OVERTURE",
                    "number": number,
                    "street": street,
                    "unit": str(unit or ""),
                    "postcode": str(postcode or ""),
                    "city": "Pietralunga",
                    "country": str(country or "IT"),
                    "method": "Overture supplementary address"
                }
            }

            file.write(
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
            MIN_LON,
            MIN_LAT,
            MAX_LON,
            MAX_LAT
        ],
        "note": (
            "Supplementary addresses. "
            "Not verified as official civic numbers."
        )
    }

    stats_file.write_text(
        json.dumps(stats, indent=2),
        encoding="utf-8"
    )

    print("\nBUILD COMPLETED")
    print(json.dumps(stats, indent=2))

    con.close()


if __name__ == "__main__":
    main()
