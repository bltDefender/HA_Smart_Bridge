"""Konfiguration aus Umgebung; Secrets kommen aus Docker Secrets (`*_FILE`)."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

_CSP_SOURCE = re.compile(r"^(?:'self'|'none'|\*|[A-Za-z][A-Za-z0-9+.-]*:|[A-Za-z0-9*.:/-]+)$")


def parse_frame_ancestors(value: str) -> str:
    """CSP-Quellenliste für `frame-ancestors`; `self`/`none` dürfen ohne Quotes stehen."""
    sources = [f"'{s}'" if s in ("self", "none") else s for s in value.split()]
    if not sources or not all(_CSP_SOURCE.match(s) for s in sources):
        raise ValueError(f"ungültige UI_FRAME_ANCESTORS: {value!r}")
    return " ".join(sources)


def _secret(env: Mapping[str, str], name: str) -> str | None:
    file_var = env.get(f"{name}_FILE")
    if file_var:
        return Path(file_var).read_text(encoding="utf-8").strip()
    return env.get(name) or None


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    ha_url: str | None
    ha_token: str | None = None
    ha_mcp_url: str | None = None
    mqtt_host: str | None = None
    mqtt_port: int = 1883
    mqtt_user: str | None = None
    mqtt_password: str | None = None
    qdrant_url: str | None = None
    embed_model: str = "intfloat/multilingual-e5-small"
    embed_cache_dir: Path | None = None
    state_history_days: int = 14
    mcp_server_enabled: bool = False
    mcp_server_token: str | None = None
    latitude: float = 52.4
    longitude: float = 13.1
    tz: str = "Europe/Berlin"
    holiday_country: str = "DE"
    holiday_subdiv: str | None = "BB"
    log_level: str = "INFO"
    dry_run: bool = False
    executor: str = "mcp"
    config_dir: Path = Path("config")
    data_dir: Path = Path("data")
    approval_notify_service: str | None = None
    bridge_public_url: str | None = None
    approval_secret: str | None = None
    ui_token: str | None = None
    ui_dist_dir: Path | None = None
    ui_frame_ancestors: str = "'self'"
    approval_ttl_hours: int = 24
    rule_scan_seconds: float = 2.0
    admin_token: str | None = None
    state_source: str = "ws"  # ws | mqtt (HA mqtt_statestream)
    statestream_base_topic: str = "homeassistant"
    statestream_attributes: bool = True  # HA publish_attributes; false → Metadaten per WS
    mqtt_command_topic: str = "smart_bridge/ha/call_service"
    haus3d_command_topic: str = "smart_bridge/haus3d/command"
    proxy_allowed_origins: tuple[str, ...] = ()

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        e = os.environ if env is None else env
        executor = e.get("EXECUTOR", "mcp")
        if executor not in {"mcp", "ws", "auto", "mqtt"}:
            raise ValueError(f"EXECUTOR must be mcp|ws|auto|mqtt, got {executor!r}")
        state_source = e.get("STATE_SOURCE", "ws") or "ws"
        if state_source not in {"ws", "mqtt"}:
            raise ValueError(f"STATE_SOURCE must be ws|mqtt, got {state_source!r}")
        tz = e.get("TZ", "Europe/Berlin")
        ZoneInfo(tz)  # früh scheitern bei ungültiger Zeitzone
        return cls(
            ha_url=e.get("HA_URL") or None,
            ha_token=_secret(e, "HA_TOKEN"),
            ha_mcp_url=e.get("HA_MCP_URL") or None,
            mqtt_host=e.get("MQTT_HOST") or None,
            mqtt_port=int(e.get("MQTT_PORT", "1883")),
            mqtt_user=e.get("MQTT_USER") or None,
            mqtt_password=_secret(e, "MQTT_PASSWORD"),
            qdrant_url=e.get("QDRANT_URL") or None,
            embed_model=e.get("EMBED_MODEL", "intfloat/multilingual-e5-small"),
            embed_cache_dir=Path(e["EMBED_CACHE_DIR"]) if e.get("EMBED_CACHE_DIR") else None,
            state_history_days=int(e.get("STATE_HISTORY_DAYS", "14")),
            mcp_server_enabled=_bool(e.get("MCP_SERVER_ENABLED"), False),
            mcp_server_token=_secret(e, "MCP_SERVER_TOKEN"),
            latitude=float(e.get("LATITUDE", "52.4")),
            longitude=float(e.get("LONGITUDE", "13.1")),
            tz=tz,
            holiday_country=e.get("HOLIDAY_COUNTRY", "DE"),
            holiday_subdiv=e.get("HOLIDAY_SUBDIV", "BB") or None,
            log_level=e.get("LOG_LEVEL", "INFO").upper(),
            dry_run=_bool(e.get("DRY_RUN"), False),
            executor=executor,
            config_dir=Path(e.get("CONFIG_DIR", "config")),
            data_dir=Path(e.get("DATA_DIR", "data")),
            approval_notify_service=e.get("APPROVAL_NOTIFY_SERVICE") or None,
            bridge_public_url=(e.get("BRIDGE_PUBLIC_URL") or "").rstrip("/") or None,
            approval_secret=_secret(e, "APPROVAL_SECRET"),
            ui_token=_secret(e, "UI_TOKEN"),
            ui_dist_dir=Path(e["UI_DIST_DIR"]) if e.get("UI_DIST_DIR") else None,
            ui_frame_ancestors=parse_frame_ancestors(e.get("UI_FRAME_ANCESTORS") or "self"),
            approval_ttl_hours=int(e.get("APPROVAL_TTL_HOURS", "24")),
            rule_scan_seconds=float(e.get("RULE_SCAN_SECONDS", "2")),
            admin_token=_secret(e, "ADMIN_TOKEN"),
            state_source=state_source,
            statestream_base_topic=(e.get("STATESTREAM_BASE_TOPIC") or "homeassistant").strip("/"),
            statestream_attributes=_bool(e.get("STATESTREAM_ATTRIBUTES"), True),
            mqtt_command_topic=e.get("MQTT_COMMAND_TOPIC") or "smart_bridge/ha/call_service",
            haus3d_command_topic=e.get("HAUS3D_COMMAND_TOPIC") or "smart_bridge/haus3d/command",
            proxy_allowed_origins=tuple((e.get("PROXY_ALLOWED_ORIGINS") or "").split()),
        )
