"""TLS for the asyncpg connections (APP_OPS_DB_SSLMODE), default off so the dev stack is unchanged.

- ``disable``: no TLS (default).
- ``require``: encrypted, server certificate not verified (libpq ``require`` semantics).
- ``verify-full``: encrypted, certificate chain and host name verified against ``APP_OPS_DB_SSLROOTCERT``
  (or the system store when it is empty).
"""

from __future__ import annotations

import ssl
from typing import Optional

MODES = ("disable", "require", "verify-full")


def ssl_context(mode: str, ca_file: Optional[str] = None) -> Optional[ssl.SSLContext]:
    if mode == "disable":
        return None
    if mode == "require":
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if mode == "verify-full":
        return ssl.create_default_context(cafile=ca_file or None)
    raise ValueError(f"sslmode must be one of {MODES}, got {mode!r}")


def connect_args(mode: str, ca_file: Optional[str] = None) -> dict:
    """asyncpg ``connect_args`` fragment; empty when TLS is off."""
    ctx = ssl_context(mode, ca_file)
    return {} if ctx is None else {"ssl": ctx}
