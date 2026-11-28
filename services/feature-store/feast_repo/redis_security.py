"""Redis TLS and AUTH for the Feast coordination client, read from the environment.

The same three variables fill the online store connection string in feature_store.yaml (Feast expands ``${VAR}``
there), so both Redis paths switch together:

    FEAST_REDIS_SSL        "true" turns TLS on (default false)
    FEAST_REDIS_CA_CERTS   path of the CA bundle that signed the server certificate (empty = system store)
    FEAST_REDIS_PASSWORD   AUTH password, from a Secret (empty = no AUTH)

With nothing set the options are empty and the client behaves as before.
"""

import os
from typing import Mapping, Optional

_TRUE = ("1", "true", "yes", "on")


def redis_client_options(env: Optional[Mapping[str, str]] = None) -> dict:
    """Extra keyword arguments for redis.Redis."""
    env = os.environ if env is None else env
    options: dict = {}
    if (env.get("FEAST_REDIS_SSL") or "").strip().lower() in _TRUE:
        options["ssl"] = True
        if env.get("FEAST_REDIS_CA_CERTS"):
            options["ssl_ca_certs"] = env["FEAST_REDIS_CA_CERTS"]
    if env.get("FEAST_REDIS_PASSWORD"):
        options["password"] = env["FEAST_REDIS_PASSWORD"]
    return options
