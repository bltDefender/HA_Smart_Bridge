"""Risikostufen (`config/policy.yaml`). Die Stufe folgt immer dem Inhalt einer Regel, nie dem Pfad.

Stufe 0: nur Alerts. Stufe 1: Aktionen auf unkritischen Diensten (Allowlist).
Stufe 2: alles andere, auch Unbekanntes (fail-safe) → `shadow`, bis außerhalb von MCP/UI
freigegeben.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from .rules.models import Action, Rule


def _globs(raw: Any, default: tuple[str, ...]) -> tuple[str, ...]:
    if raw is None:
        return default
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError("policy: glob lists must be lists of strings")
    return tuple(raw)


def _cooldowns(raw: Any, default: tuple[tuple[str, float], ...]) -> tuple[tuple[str, float], ...]:
    if raw is None:
        return default
    if not isinstance(raw, dict):
        raise ValueError("policy: tier1.cooldowns must be a mapping of service glob to seconds")
    out: dict[str, float] = {}
    for key, value in raw.items():
        if (
            not isinstance(key, str)
            or isinstance(value, bool)
            or not isinstance(value, int | float)
        ):
            raise ValueError("policy: tier1.cooldowns must map service globs to seconds")
        if value < 0:
            raise ValueError(f"policy: tier1.cooldowns[{key!r}] must not be negative")
        out[key] = float(value)
    return tuple(out.items())


# Dienste, die externe Geräte aufwecken (Fahrzeug-API: 12-V-Batterie, Tageslimit der API).
DEFAULT_COOLDOWNS: tuple[tuple[str, float], ...] = (("kia_uvo.force_update", 900.0),)


def _match(value: str, patterns: Iterable[str]) -> bool:
    return any(fnmatchcase(value, p) for p in patterns)


def mqtt_filter_matches(topic: str, pattern: str) -> bool:
    """MQTT-Topic-Filter: `+` = genau eine Ebene, `#` = Rest (nur als letzte Ebene)."""
    t, f = topic.split("/"), pattern.split("/")
    for i, part in enumerate(f):
        if part == "#":
            return i == len(f) - 1
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(t) == len(f)


def _topic_match(topic: str, patterns: Iterable[str]) -> bool:
    """Freigegebene MQTT-Topics: MQTT-Filter (`+`, `#`) oder Glob (`*`, `?`)."""
    for p in patterns:
        if ("+" in p.split("/") or "#" in p.split("/")) and mqtt_filter_matches(topic, p):
            return True
        if fnmatchcase(topic, p):
            return True
    return False


@dataclass(frozen=True)
class Policy:
    max_fires_per_day: float = 20
    backtest_days: int = 7
    max_activations_per_hour: int = 30
    writes_per_hour: int = 30
    tier1_services: tuple[str, ...] = ("light.*", "switch.*", "notify.*", "input_*.*")
    tier1_deny_services: tuple[str, ...] = ()
    tier1_deny_entities: tuple[str, ...] = (
        "switch.*wallbox*",
        "switch.*garage*",
        "switch.*sg_ready*",
    )
    tier1_tools: tuple[str, ...] = ()
    mqtt_allowed_topics: tuple[str, ...] = ()
    webhook_allowed_urls: tuple[str, ...] = ()
    tier1_cooldowns: tuple[tuple[str, float], ...] = DEFAULT_COOLDOWNS
    tier2_services: tuple[str, ...] = (
        "lock.*",
        "alarm_control_panel.*",
        "climate.*",
        "valve.*",
        "cover.*garage*",
    )
    tier2_entities: tuple[str, ...] = (
        "lock.*",
        "alarm_control_panel.*",
        "climate.*",
        "valve.*",
        "*garage*",
        "*wallbox*",
        "*waermepumpe*",
        "*sg_ready*",
    )
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @classmethod
    def load(cls, path: Path) -> Policy:
        if not path.is_file():
            return cls()
        data = YAML(typ="safe").load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError("policy.yaml must be a mapping")
        limits = data.get("limits") or {}
        t1, t2 = data.get("tier1") or {}, data.get("tier2") or {}
        d = cls()
        return cls(
            max_fires_per_day=float(limits.get("max_fires_per_day", d.max_fires_per_day)),
            backtest_days=int(limits.get("backtest_days", d.backtest_days)),
            max_activations_per_hour=int(
                limits.get("max_activations_per_hour", d.max_activations_per_hour)
            ),
            writes_per_hour=int(limits.get("writes_per_hour", d.writes_per_hour)),
            tier1_services=_globs(t1.get("services"), d.tier1_services),
            tier1_deny_services=_globs(t1.get("deny_services"), d.tier1_deny_services),
            tier1_deny_entities=_globs(t1.get("deny_entities"), d.tier1_deny_entities),
            tier1_tools=_globs(t1.get("tools"), d.tier1_tools),
            mqtt_allowed_topics=_globs(t1.get("mqtt_topics"), d.mqtt_allowed_topics),
            webhook_allowed_urls=_globs(t1.get("webhook_urls"), d.webhook_allowed_urls),
            tier1_cooldowns=_cooldowns(t1.get("cooldowns"), d.tier1_cooldowns),
            tier2_services=_globs(t2.get("services"), d.tier2_services),
            tier2_entities=_globs(t2.get("entities"), d.tier2_entities),
            raw=data,
        )

    def cooldown_for(self, service: str) -> float | None:
        """Mindestabstand in Sekunden zwischen zwei Aufrufen eines Dienstes über den Modell-Proxy.

        Mehrere passende Muster: der längste Abstand gilt. `None`, wenn kein Muster passt.
        """
        hits = [sec for pat, sec in self.tier1_cooldowns if fnmatchcase(service, pat)]
        return max(hits) if hits else None

    # --- Stufe bestimmen -------------------------------------------------------

    def tier_of(self, rule: Rule) -> int:
        bound = list(rule.per_entity or [])
        actions = [*(rule.actions or []), *(rule.on_activate or []), *(rule.on_clear or [])]
        return max((self._action_tier(a, bound) for a in actions), default=0)

    def action_tier(self, action: Action) -> int:
        """Stufe einer einzelnen Aktion (z. B. Schaltbefehl über den Modell-Proxy)."""
        return self._action_tier(action, [])

    def _action_tier(self, action: Action, bound: list[str]) -> int:
        extra = action.model_extra or {}
        kind = action.type
        if kind in ("delay", "wait_for"):
            return 0
        if kind == "choose":
            nested = [a for c in extra["choices"] for a in c["then"]]
            nested += extra.get("default") or []
            return max(
                (self._action_tier(Action.model_validate(a), bound) for a in nested), default=0
            )
        if kind == "if":
            nested = [*extra["then"], *(extra.get("else") or [])]
            return max(
                (self._action_tier(Action.model_validate(a), bound) for a in nested), default=0
            )
        found = _entity_ids(extra)
        if any("{{" in e for e in found):
            found |= set(bound)  # per_entity: das Template steht für alle gebundenen Entities
        entities = sorted(found)
        if _any_match(entities, self.tier2_entities):
            return 2
        if kind == "mqtt_publish":
            return 1 if _topic_match(str(extra.get("topic", "")), self.mqtt_allowed_topics) else 2
        if kind == "webhook":
            return 1 if _match(str(extra.get("url", "")), self.webhook_allowed_urls) else 2
        if kind == "ha_tool":
            return 1 if _match(str(extra.get("tool", "")), self.tier1_tools) else 2
        service = str(extra.get("service") or ("notify.notify" if kind == "notify" else ""))
        if not service or _match(service, self.tier2_services):
            return 2
        if _match(service, self.tier1_deny_services) or _any_match(
            entities, self.tier1_deny_entities
        ):
            return 2
        return 1 if _match(service, self.tier1_services) else 2


def _any_match(values: Iterable[str], patterns: Iterable[str]) -> bool:
    pats = tuple(patterns)
    return any(_match(v, pats) for v in values)


def _entity_ids(value: Any) -> set[str]:
    """Alle `entity_id`-Werte (auch verschachtelt, auch Listen) einer Aktion."""
    found: set[str] = set()
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key == "entity_id":
                found.update([item] if isinstance(item, str) else _strings(item))
            else:
                found |= _entity_ids(item)
    elif isinstance(value, list):
        for item in value:
            found |= _entity_ids(item)
    return found


def _strings(item: Any) -> list[str]:
    return [i for i in item if isinstance(i, str)] if isinstance(item, list) else []
