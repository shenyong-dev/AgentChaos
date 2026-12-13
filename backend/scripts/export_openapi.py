"""Export or verify docs/architecture/openapi.json against the FastAPI application."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.export_contracts import contract_bytes, destination, openapi_schema

DESTINATION = destination / "openapi.json"


def expected_openapi_bytes() -> bytes:
    return contract_bytes(DESTINATION, openapi_schema)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check whether docs/architecture/openapi.json matches the current FastAPI app.",
    )
    args = parser.parse_args(argv)
    payload = expected_openapi_bytes()
    if args.check:
        if not DESTINATION.exists() or DESTINATION.read_bytes() != payload:
            print(
                "OpenAPI contract drift detected: run python scripts/export_openapi.py",
                file=sys.stderr,
            )
            return 1
        spec = json.loads(payload.decode("utf-8"))
        print(f"OpenAPI contract matches application ({len(spec['paths'])} paths).")
        return 0
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    DESTINATION.write_bytes(payload)
    spec = json.loads(payload.decode("utf-8"))
    print(f"Exported {DESTINATION.name} ({len(spec['paths'])} paths).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
