"""Administrationsmodus: Name/Raum-Zuordnung direkt in HA pflegen.

Bewusst getrennt von `/ui` (read-only, siehe `ui/routes.py`). Dieses Modul schreibt gezielt
in die HA-Registry (Gerätename, Raum) und braucht dafür einen eigenen Token (`ADMIN_TOKEN`).
Es läuft außerhalb der Regel-Engine und der Freigabe-Pipeline (`approvals.py`): Name und Raum
sind reine Metadaten, keine steuernden Aktionen.
"""

from .routes import PREFIX, build_admin_router
from .service import AdminError, AdminService

__all__ = ["PREFIX", "AdminError", "AdminService", "build_admin_router"]
