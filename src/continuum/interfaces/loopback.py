# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Only this computer may talk to Continuum's local servers."""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def hostname(host_header: str | None) -> str | None:
    """Host header -> hostname without port ('[::1]:8765' -> '::1')."""
    if not host_header:
        return None
    return urlsplit(f"//{host_header}").hostname


def is_loopback(host: str | None) -> bool:
    if host is None:
        return False
    if host in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def protect(app: FastAPI) -> None:
    @app.middleware("http")
    async def loopback_only(request: Request, call_next: Any) -> Any:
        client = request.client.host if request.client else None
        if not is_loopback(client):
            return JSONResponse({"detail": "loopback access only"}, status_code=403)
        # DNS rebinding: a web page whose domain resolves to 127.0.0.1 reaches us from a
        # loopback client, so the Host (and any browser Origin) must name loopback too.
        if not is_loopback(hostname(request.headers.get("host"))):
            return JSONResponse({"detail": "invalid Host header"}, status_code=403)
        origin = request.headers.get("origin")
        if origin is not None and not is_loopback(urlsplit(origin).hostname):
            return JSONResponse({"detail": "cross-origin requests are refused"},
                                status_code=403)
        return await call_next(request)
