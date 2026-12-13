from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


LOAN_API = Path(__file__).resolve().parents[3] / "services/loan-api"


def _pins(path: Path) -> dict[str, str]:
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        requirement = line.partition("#")[0].strip()
        if not requirement:
            continue
        parsed = Requirement(requirement)
        for specifier in parsed.specifier:
            if specifier.operator == "==" and not specifier.version.endswith(".*"):
                pins[canonicalize_name(parsed.name)] = specifier.version
    return pins


def test_shared_loan_api_image_dependency_pins_match():
    api = _pins(LOAN_API / "requirements-api.txt")
    consumers = _pins(LOAN_API / "src/entrypoints/requirements.txt")

    mismatches = [
        f"{name}: API pins {api[name]}, consumers pin {consumers[name]}"
        for name in sorted(api.keys() & consumers.keys())
        if api[name] != consumers[name]
    ]
    assert not mismatches, "\n".join(mismatches)
