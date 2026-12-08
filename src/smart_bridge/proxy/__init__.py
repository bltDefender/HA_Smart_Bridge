"""Modell-Proxy: HA-kompatible Schnittstelle für das 3D-Modell (lesen und Stufe-1-Schalten).

Getrennt von `/ui` (read-only). Schreibzugriffe laufen durch `policy.py` (Stufe 2 gesperrt),
Kill-Switch und Audit (`actor="proxy"`). Token: `ADMIN_TOKEN`.
"""

from .routes import PREFIX, build_proxy_router
from .service import ProxyError, ProxyService, ha_state

__all__ = ["PREFIX", "ProxyError", "ProxyService", "build_proxy_router", "ha_state"]
