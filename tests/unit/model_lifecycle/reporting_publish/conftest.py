"""``services/model-lifecycle/reporting-publish`` has a hyphen, so register it as the package ``reporting_publish`` (its name in the image)."""

import importlib.util
from pathlib import Path
import sys

_DIR = Path(__file__).resolve().parents[4] / "services" / "model-lifecycle" / "reporting-publish"
if "reporting_publish" not in sys.modules:
    spec = importlib.util.spec_from_file_location("reporting_publish", _DIR / "__init__.py", submodule_search_locations=[str(_DIR)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["reporting_publish"] = module
    spec.loader.exec_module(module)
