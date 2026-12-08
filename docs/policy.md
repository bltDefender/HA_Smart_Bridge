# Policy und Freigabe

`config/policy.yaml` ist für Claude/MCP nicht beschreibbar (`.claude/settings.json` deny, im Dev-Container read-only gemountet). Fehlt die Datei, gelten eingebaute Standards.

## Stufen (nach Inhalt, nicht nach Pfad)
- **0**: nur Alerts (und `delay`/`wait_for`) → sofort aktiv.
- **1**: nur Aktionen auf der Allowlist (`light.*`, `switch.*`, `notify.*`, `input_*`; `mqtt_publish`/`webhook`/`ha_tool` nur wenn explizit erlaubt) → sofort aktiv, Rate-Limit.
  `tier1.mqtt_topics` versteht MQTT-Filter (`cmnd/Rollladen/+/TuyaSend2`, `cmnd/Rollladen/#`) und Glob-Muster (`cmnd/Rollladen/*`).
- **2**: alles andere (fail-safe), insbesondere `lock.*`, `alarm_control_panel.*`, `climate.*`, `valve.*`, Garage, Wallbox, Wärmepumpe/SG-Ready → Status `shadow`.
- `choose`/`if` werden rekursiv geprüft; Templates (`per_entity`) werden mit den gebundenen Entities aufgelöst. Die höchste Stufe gewinnt.

## Cooldowns (Modell-Proxy)
`tier1.cooldowns` legt je Dienst-Glob einen Mindestabstand in Sekunden fest. Er gilt für
Stufe-1-Befehle über den Modell-Proxy (`/proxy`), nicht für Regelaktionen (dort greifen
Circuit-Breaker und `max_activations_per_hour`). Passen mehrere Muster, gilt der längste
Abstand. Ein Aufruf innerhalb des Abstands wird mit `rate_limited` (HTTP 429) abgelehnt und
mit `result="rejected_cooldown"` auditiert; fehlgeschlagene Aufrufe starten keinen Cooldown.

Fehlt der Schlüssel, gilt der eingebaute Standard `kia_uvo.force_update: 900` (weckt das
Fahrzeug, belastet die 12-V-Batterie und das Tageslimit der Hersteller-API). Wer
`tier1.cooldowns` setzt, ersetzt den Standard vollständig:

```yaml
tier1:
  cooldowns:
    "kia_uvo.force_update": 900
```

## Shadow und Freigabe
Shadow-Regeln werten Bedingungen aus, Aktionen werden nur geloggt und als Alert „Schattenregel hätte … ausgelöst“ gezeigt. Aktivierung:
- `bridge pending` · `bridge approve <id>` · `bridge reject <id>` (`docker compose exec bridge ...`)
- oder HA-Benachrichtigung mit Buttons (`APPROVAL_NOTIFY_SERVICE`, `BRIDGE_PUBLIC_URL`) → signierter, einmal nutzbarer Link `/api/approvals/{token}` (GET zeigt nur eine Bestätigungsseite, POST löst ein). Tokens laufen nach `APPROVAL_TTL_HOURS` ab.
- oder per UI-Button (`POST /ui/api/rules/{id}/decision`, bewusste Schreib-Ausnahme vom
  read-only-Grundsatz, siehe `docs/architecture.md` und `docs/ui.md`). Audit-Actor ist dabei `"ui"`
  statt `"cli"`, ansonsten identischer Weg über `RuleManager.decide()` → `ApprovalStore.decide()`.

Die Freigabe gilt für den Inhaltshash der Regel (ohne `intent`, `title`, `tags`, `version`, `status`, `locked`, `enabled`). Ändert sich Logik oder Aktion, fällt die Regel zurück auf `shadow`. Beides schreibt Audit-Einträge; MCP hat keinen Zugriff.

Unabhängig von der Freigabe gibt es in der UI einen manuellen Testlauf (`POST
/ui/api/rules/{id}/trigger`): er feuert die Aktionen einer Regel sofort über denselben
`ActionExecutor`, ohne auf Trigger/Bedingung zu warten. Das ist ebenfalls eine bewusste
Schreib-Ausnahme, umgeht aber nicht die Freigabe-Pflicht: eine noch nicht freigegebene
Stufe-2-Regel feuert auch beim Testlauf nur als Schattenregel (`shadow: true` in der Antwort,
keine echte Aktion).

## Schutzmechanismen
- **Pipeline** (jede Änderung, atomar): Schema/Pydantic → Entity-Existenz (mit Vorschlägen) → Modell-Ziele (Warnung) → Dubletten/Konflikte → Pflicht-Backtest → Stufe. Konflikte blockieren nur auf Stufe 2.
- **Schleifenschutz**: Zyklen aus ≥ 2 Regeln werden abgelehnt (Selbst-Schleifen nicht). Circuit-Breaker: mehr als `max_activations_per_hour` → Regel `disabled` plus Alert `trip_<id>`; Update oder Aktivieren setzt zurück.
- **Versionierung**: `config/rules/` ist ein Git-Repo (Autor `claude-mcp` bzw. `file`, Message = `intent`).
- **Datei-Watcher**: Ungültige Datei → letzte gültige Version bleibt aktiv, Alert `file_<name>`, nie im Verlauf.
