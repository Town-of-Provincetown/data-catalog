"""CLI for Town of Provincetown vertical datum registry and conversions (#210)."""

from __future__ import annotations

import argparse
import json
import sys

from maps.datums.convert import convert_water_level, datum_summary


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Provincetown verified vertical datum tool")
    p.add_argument("--from-datum", dest="from_datum")
    p.add_argument("--to-datum", dest="to_datum")
    p.add_argument("--value", type=float)
    p.add_argument("--lon", type=float, default=None)
    p.add_argument("--lat", type=float, default=None)
    args = p.parse_args(argv)
    if args.from_datum and args.to_datum and args.value is not None:
        print(json.dumps(convert_water_level(args.value, args.from_datum, args.to_datum, lon=args.lon, lat=args.lat), indent=2))
    else:
        print(json.dumps(datum_summary(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
