"""Download continuous USGS Water Data observations as a CSV."""

import argparse
import csv
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ENDPOINT = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items"
STATION = "USGS-582202134215701"
FIELDS = (
    "time", "monitoring_location_id", "parameter_code", "time_series_id",
    "statistic_id", "value", "unit_of_measure", "approval_status", "qualifier",
    "last_modified", "method_category",
)


def observations(station, window, parameter):
    query = {
        "f": "json",
        "monitoring_location_id": station,
        "datetime": window,
        "skipGeometry": "true",
        "limit": 1000,
    }
    if parameter is not None:
        query["parameter_code"] = parameter
    url = f"{ENDPOINT}?{urlencode(query)}"
    while url:
        request = Request(url, headers={"Accept": "application/geo+json"})
        with urlopen(request, timeout=60) as response:
            page = json.load(response)
        for feature in page["features"]:
            row = feature["properties"]
            if isinstance(row.get("qualifier"), list):
                row["qualifier"] = json.dumps(row["qualifier"])
            yield row
        url = next((link["href"] for link in page["links"] if link["rel"] == "next"), None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--station", default=STATION, help="USGS monitoring location ID")
    parser.add_argument("--window", default="P7D", help="ISO duration or UTC start/end interval")
    parser.add_argument("--parameter", help="USGS parameter code, such as 00021 for air temperature")
    parser.add_argument("--output", required=True, type=Path, help="destination CSV path")
    args = parser.parse_args()

    temporary_path = None
    count = 0
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=args.output.parent,
            prefix=f".{args.output.name}.", delete=False,
        ) as out:
            temporary_path = Path(out.name)
            writer = csv.DictWriter(out, fieldnames=FIELDS, extrasaction="ignore")
            writer.writeheader()
            for row in observations(args.station, args.window, args.parameter):
                writer.writerow(row)
                count += 1
        if count == 0:
            parser.exit(1, "USGS returned no observations for this query. No CSV was written.\n")
        temporary_path.replace(args.output)
    except HTTPError as exc:
        parser.exit(1, f"USGS returned HTTP {exc.code}: {exc.reason}\n")
    except (URLError, OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Download failed: {exc}\n")
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    print(f"Saved {count:,} observations to {args.output}")


if __name__ == "__main__":
    main()
