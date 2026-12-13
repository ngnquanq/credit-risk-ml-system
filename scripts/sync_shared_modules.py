"""Sync vendored Python modules from their canonical sources in libs/."""

import argparse
from pathlib import Path

MODULE_COPIES = {
    "libs/transport_security/kafka_security.py": (
        "services/feature-store/feast_repo/kafka_security.py",
        "services/stream-features/flink/jobs/kafka_security.py",
    ),
    "libs/observability/tracing.py": ("services/feature-store/feast_repo/application_trace.py",),
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Report missing or differing copies without writing them.")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    status = 0
    for source, copies in MODULE_COPIES.items():
        expected = (root / source).read_bytes()
        for copy in copies:
            destination = root / copy
            try:
                actual = destination.read_bytes()
            except FileNotFoundError:
                actual = None
            if actual == expected:
                continue
            if args.check:
                print(f"{copy} differs from {source}")
                status = 1
            else:
                destination.write_bytes(expected)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
