"""The routing file: which model versions score (champion) and which only shadow (challenger).

The promoter writes it as the ConfigMap ``scoring-routing`` (key ``routing.json``), mounted as a file:

    {"model": "credit_risk", "champion": "7", "challenger": "8" | null, "previous": "6" | null,
     "updated_at": "<iso>", "manifests": {"7": "<sha256 of manifest.json>", ...},
     "roles": {"champion": {"triton_model": "credit_risk", "bundle_uri": "s3://model-bundles/credit_risk/7"}, ...}}

``RoutingWatcher.poll`` reads the file and reports a change only when its content changed. An
unreadable or invalid file never replaces the routing in use.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class ServingRoute:
    triton_model: str | None = None
    bundle_uri: str | None = None


@dataclass(frozen=True)
class Routing:
    model: str = "credit_risk"
    champion: Optional[str] = None
    challenger: Optional[str] = None
    previous: Optional[str] = None
    updated_at: Optional[str] = None
    manifests: Mapping[str, str] = field(default_factory=dict)
    roles: Mapping[str, ServingRoute] = field(default_factory=dict)

    def bundle_uri(self, version: str) -> str | None:
        role = "champion" if self.champion == version else "challenger"
        return self.roles.get(role, ServingRoute()).bundle_uri

    def triton_model(self, role: str) -> str | None:
        return self.roles.get(role, ServingRoute()).triton_model

    @property
    def versions(self) -> list[str]:
        """Versions that must be loaded: champion first, then challenger."""
        return [v for v in (self.champion, self.challenger) if v]

    def describe(self) -> dict[str, Any]:
        return {
            "champion": self.champion,
            "challenger": self.challenger,
            "previous": self.previous,
            "updated_at": self.updated_at,
        }


def _version(value: Any) -> Optional[str]:
    return None if value in (None, "") else str(value)


def parse_routing(text: str) -> Routing:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("routing.json must be a JSON object")
    manifests = data.get("manifests") or {}
    if not isinstance(manifests, dict):
        raise ValueError("routing.json 'manifests' must be an object")
    roles = data.get("roles", {})
    if not isinstance(roles, dict):
        raise ValueError("routing.json 'roles' must be an object")
    serving = {}
    for role, route in roles.items():
        if not isinstance(route, dict):
            raise ValueError(f"routing.json role {role} must be an object")
        model, uri = route.get("triton_model"), route.get("bundle_uri")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise ValueError(f"routing.json role {role} has an invalid Triton model")
        if uri is not None:
            bucket, _, prefix = uri.removeprefix("s3://").partition("/") if isinstance(uri, str) else ("", "", "")
            if not bucket or not prefix.strip("/") or not uri.startswith("s3://"):
                raise ValueError(f"routing.json role {role} has an invalid bundle URI")
        serving[role] = ServingRoute(model, uri)
    return Routing(
        model=str(data.get("model") or "credit_risk"),
        champion=_version(data.get("champion")),
        challenger=_version(data.get("challenger")),
        previous=_version(data.get("previous")),
        updated_at=_version(data.get("updated_at")),
        manifests={str(k): str(v) for k, v in manifests.items()},
        roles=serving,
    )


class RoutingWatcher:
    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._text: Optional[str] = None
        self.current = Routing()

    def poll(self) -> tuple[Routing, bool, Optional[str]]:
        """Return (routing, changed, error). ``error`` is set when the file could not be used."""
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self.current, False, None
        except OSError as exc:
            return self.current, False, f"unreadable: {exc}"
        if text == self._text:
            return self.current, False, None
        try:
            routing = parse_routing(text)
        except (ValueError, TypeError) as exc:
            self._text = text  # report the bad content once, not on every poll
            return self.current, False, f"invalid: {exc}"
        self._text = text
        changed = routing != self.current
        self.current = routing
        return routing, changed, None
