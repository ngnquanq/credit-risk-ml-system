"""Entry point inside the Superset image: python /app/crs/provision.py (see crs_bi/ for the modules)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from crs_bi.apply import main  # noqa: E402

if __name__ == "__main__":
    main()
