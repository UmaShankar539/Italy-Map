
import json
import math
from pathlib import Path

import duckdb


# ==================================================
# CONFIGURATION
# ==================================================

ROOT = Path(__file__).resolve().parents[1]

BUILD = ROOT / "build"
BUILD.mkdir(parents=True, exist_ok=True)

# Pietralunga, Italy
# Test coordinates: 43.442341, 12.437942

MIN_LON = 12.425
MIN_LAT = 43.430
MAX_LON = 12.451
MAX_LAT = 43.455

RELEASE = "2026-11-18.0"

PARQUET = (
    f"s3://overturemaps-us-west-2/release/{RELEASE}/"
    "theme=addresses/type=address/*"
)

OUTPUT_FILE = BUILD / "overture_test.geojsonl"
STATS_FILE = BUILD / "overture_test_stats.json"


# ==================================================
# HELPER FUNCTIONS
# ==================================================

def normalize(value):
    return " ".join(
        str(value or "").casefold().split()
    )


def load_existing(path):
    records = []

    if not path.exists():
        print(f"Existing file not found: {path}")
        return records

    with path.open("r", encoding="utf-8") as file:
        for line in file:
            try:
                feature = json.loads(line)

                geometry = feature.get("geometry", {})
                coordinates = geometry.get("coordinates", [])

                if len(coordinates) < 2:
                    continue

                properties = feature.get("properties", {})

                records.append({
                    "lon": float(coordinates[0]),
                    "lat": float(coordinates[1]),
                    "number": normalize(
                        properties.get("number")
                    ),
                    "street": normalize(
                        properties.get("street")
                    )
                })

            except (ValueError, KeyError, TypeError):
                continue

    return records


def distance_metres(lon1, lat1, lon2, lat2):
    """
    Approximate distance between two geographic points.
    """

    mean_lat = math.radians((lat1 + lat2) / 2)

    dx = (
        (lon1 - lon2)
        * 111320
        * math.cos(mean_lat)
    )

    dy = (lat1 - lat2) * 111320

    return math.sqrt(dx * dx + dy * dy)


def is_duplicate(lon, lat, number, street, existing):

    for old in existing:

        if number != old["number"]:
            continue

        distance = distance_metres(
            lon,
            lat,
            old["lon"],
            old["lat"]
        )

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


def write_stats(stats):

    STATS_FILE.write_text(
        json.dumps(stats, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    print("\n========== OVERTURE RESULTS ==========")
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    print("======================================")


# ==================================================
# MAIN
# ==================================================

def main():

    print("\nStarting Overture address extraction")
    print("Release:", RELEASE)
    print("Test area: Pietralunga, Italy")
    print("Coordinates: 43.442341, 12.437942")

    # ----------------------------------------------
    # Load existing ANNCSU and OSM addresses
    # ----------------------------------------------

    print("\nLoading existing address records...")

    existing = (
        load_existing(BUILD / "anncsu.geojsonl")
        + load_existing(BUILD / "osm.geojsonl")
    )

    print("Existing addresses:", len(existing))

    # ----------------------------------------------
    # Connect to DuckDB
    # ----------------------------------------------

    print("\nConnecting to Overture Maps...")

    con = duckdb.connect()

    try:

        con.execute("INSTALL spatial")
        con.execute("LOAD spatial")

        con.execute("INSTALL httpfs")
        con.execute("LOAD httpfs")

        con.execute("SET s3_region='us-west-2'")

        # ------------------------------------------
        # Query Overture address records
        # ------------------------------------------

        print("\nSearching Overture address data...")
        print("Please wait. The first download can take time.")

        sql = f"""
            SELECT
                id,
                number,
                street,
                unit,
                postcode,
                country,
                ST_X(geometry) AS longitude,
                ST_Y(geometry) AS latitude
            FROM read_parquet(
                '{PARQUET}',
                filename=true,
                hive_partitioning=1
            )
            WHERE
                bbox.xmin <= {MAX_LON}
                AND bbox.xmax >= {MIN_LON}
                AND bbox.ymin <= {MAX_LAT}
                AND bbox.ymax >= {MIN_LAT}
                AND country = 'IT'
                AND number IS NOT NULL
                AND trim(CAST(number AS VARCHAR)) <> ''
        """

        rows = con.execute(sql).fetchall()

        print("\nRecords found:", len(rows))

        # ------------------------------------------
        # Process records
        # ------------------------------------------

        added = 0
        duplicates = 0
        invalid = 0

        # Add newly written records to the duplicate
        # list too, preventing duplicate Overture rows.

        with OUTPUT_FILE.open(
            "w",
            encoding="utf-8"
        ) as file:

            for row in rows:

                (
                    record_id,
                    number,
                    street,
                    unit,
                    postcode,
                    country,
                    lon,
                    lat
                ) = row

                if lon is None or lat is None:
                    invalid += 1
                    continue

                number = str(number).strip()
                street = str(street or "").strip()

                lon = float(lon)
                lat = float(lat)

                if not (
                    MIN_LON <= lon <= MAX_LON
                    and MIN_LAT <= lat <= MAX_LAT
                ):
                    invalid += 1
                    continue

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
                        "overture_id": str(record_id or ""),
                        "number": number,
                        "street": street,
                        "unit": str(unit or ""),
                        "postcode": str(postcode or ""),
                        "city": "Pietralunga",
                        "country": str(country or "IT"),
                        "method": "Overture supplementary address",
                        "verified": False
                    }
                }

                file.write(
                    json.dumps(
                        feature,
                        ensure_ascii=False
                    ) + "\n"
                )

                existing.append({
                    "lon": lon,
                    "lat": lat,
                    "number": normalize(number),
                    "street": normalize(street)
                })

                added += 1

                if added % 100 == 0:
                    print("New addresses added:", added)

        # ------------------------------------------
        # Save statistics
        # ------------------------------------------

        stats = {
            "source": "Overture Maps",
            "release": RELEASE,
            "pilot": "Pietralunga, Italy",
            "test_coordinates": {
                "latitude": 43.442341,
                "longitude": 12.437942
            },
            "bbox": [
                MIN_LON,
                MIN_LAT,
                MAX_LON,
                MAX_LAT
            ],
            "records_found": len(rows),
            "new_records": added,
            "duplicates_skipped": duplicates,
            "invalid_records": invalid,
            "output_file": "overture_test.geojsonl",
            "note": (
                "Supplementary Overture address records. "
                "These are not independently verified "
                "official Italian civic numbers."
            )
        }

        write_stats(stats)

        print("\nBUILD COMPLETED SUCCESSFULLY")

    except Exception as error:

        print("\nOVERTURE BUILD FAILED")
        print("Error:", str(error))

        raise

    finally:
        con.close()


if __name__ == "__main__":
    main()
