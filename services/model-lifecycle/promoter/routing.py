"""What scoring reads: ConfigMap ``scoring-routing`` key ``routing.json``. Only the promoter writes it."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Protocol

KEY = "routing.json"
ROLES = ("champion", "challenger", "previous")


@dataclass(frozen=True)
class ServingRoute:
    triton_model: str
    bundle_uri: str


@dataclass(frozen=True)
class Routing:
    model: str
    champion: str
    challenger: str | None = None
    previous: str | None = None
    updated_at: str = ""
    manifests: dict[str, str] = field(default_factory=dict)

    champion_activated_at: str | None = None
    roles: dict[str, ServingRoute] = field(default_factory=dict)

    def serving(self, version: str, default_bundle_uri: str) -> ServingRoute:
        for role in ROLES:
            if getattr(self, role) == version and role in self.roles:
                return self.roles[role]
        return ServingRoute(self.model, default_bundle_uri)

    def versions(self) -> list[str]:
        """Every version scoring may still ask Triton for, champion first."""
        seen: list[str] = []
        for v in (self.champion, self.challenger, self.previous):
            if v and v not in seen:
                seen.append(v)
        return seen

    def to_json(self) -> str:
        return json.dumps(
            {
                "model": self.model,
                "champion": self.champion,
                "challenger": self.challenger,
                "previous": self.previous,
                "updated_at": self.updated_at,
                "manifests": self.manifests,
                "champion_activated_at": self.champion_activated_at,
                "roles": {role: asdict(route) for role, route in self.roles.items()},
            },
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str) -> "Routing":
        raw = json.loads(text)
        return cls(
            model=raw["model"],
            champion=str(raw["champion"]),
            challenger=None if raw.get("challenger") is None else str(raw["challenger"]),
            previous=None if raw.get("previous") is None else str(raw["previous"]),
            updated_at=raw.get("updated_at", ""),
            champion_activated_at=raw.get("champion_activated_at"),
            manifests={str(k): v for k, v in (raw.get("manifests") or {}).items()},
            roles={role: ServingRoute(**route) for role, route in raw.get("roles", {}).items()},
        )


def plan(champion: str, challenger: str | None, current: Routing | None, keep_challenger: bool = False) -> tuple[str, str | None, str | None]:
    """The routing the aliases ask for: (champion, challenger, previous).

    ``previous`` is the old champion when the champion changes, otherwise it stays.
    """
    previous = current.previous if current else None
    if current and current.champion != champion:
        previous = current.champion
    if previous == champion:
        previous = None
    if keep_challenger:
        challenger = current.challenger if current else None
    if challenger == champion:
        challenger = None
    return champion, challenger, previous


class RoutingStore(Protocol):
    def read(self) -> Routing | None: ...
    def write(self, routing: Routing) -> None: ...


class ConfigMapRoutingStore:
    def __init__(self, namespace: str, name: str, api=None, *, in_cluster_only: bool = False):
        if api is None:
            from kubernetes import client, config

            try:
                config.load_incluster_config()
            except config.ConfigException:
                if in_cluster_only:
                    raise
                config.load_kube_config()
            api = client.CoreV1Api()
        self._api = api
        self._ns = namespace
        self._name = name

    def read(self) -> Routing | None:
        from kubernetes.client.rest import ApiException

        try:
            cm = self._api.read_namespaced_config_map(self._name, self._ns)
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise
        text = (cm.data or {}).get(KEY)
        if not text or not text.strip() or text.strip() == "{}":
            return None
        return Routing.from_json(text)  # a malformed document raises: never overwrite what we cannot read

    def write(self, routing: Routing) -> None:
        from kubernetes import client
        from kubernetes.client.rest import ApiException

        body = {"data": {KEY: routing.to_json()}}
        try:
            self._api.patch_namespaced_config_map(self._name, self._ns, body)
        except ApiException as exc:
            if exc.status != 404:
                raise
            cm = client.V1ConfigMap(metadata=client.V1ObjectMeta(name=self._name, namespace=self._ns), data=body["data"])
            self._api.create_namespaced_config_map(self._ns, cm)
