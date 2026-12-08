# UI-API (überwiegend read-only)

Alle Routen liegen unter `/ui/api`. Bis auf vier bewusste Ausnahmen (`POST .../decision`,
`.../trigger`, `.../enabled`, `.../delete`, siehe unten) akzeptieren alle Routen nur `GET`/`HEAD`. Ein Test enumeriert alle
`/ui`-Routen und wertet jede andere Methode/jeden anderen Pfad als Fehler
(`test_all_ui_routes_are_get_or_head_only_except_decision_and_trigger`). Optional schützt
`UI_TOKEN` (bzw. `UI_TOKEN_FILE`) per `Authorization: Bearer …`, für EventSource auch als `?token=`
– das gilt auch für die beiden Schreib-Routen.

## Endpunkte
| Pfad | Inhalt |
|---|---|
| `/rules` | Liste; Filter `q` (semantisch über den Katalog, sonst Text), `area`, `tag`, `tier`, `status`, `created_by` |
| `/rules/{id}` | Metadaten, YAML (read-only), `intent`, `instance_ids` (geladene Engine-Instanzen, bei `per_entity` mehrere) |
| `/rules/{id}/graph?run_id=` | `{rule_id, nodes, edges, layout_hints[, run]}` |
| `/rules/{id}/runs` | letzte Läufe aus `rule_runs` |
| `/rules/{id}/versions`, `/rules/{id}/diff?from=&to=` | Versionshistorie, Unified Diff |
| `POST /rules/{id}/decision` | Freigabe/Ablehnung (`{"decision": "approved"\|"rejected"}`); nur Stufe 2, sonst 400; auditiert `actor="ui"`, entspricht `bridge approve/reject` |
| `POST /rules/{id}/trigger` | Testlauf (`{"phase"?, "instance_id"?}`); feuert Aktionen sofort über den `ActionExecutor`, überspringt Trigger/Bedingung, nicht aber die Stufe-2-Freigabe (`shadow: true` bei noch nicht freigegebenen Regeln); 404 bei unbekannter Regel/Instanz/Phase ohne Aktionen |
| `POST /rules/{id}/enabled` | Deaktivieren/Aktivieren (`{"enabled": bool}`); läuft über `RuleManager.set_enabled` (Validierungs-Pipeline, Stufe-2-Regeln brauchen nach dem Aktivieren weiter Freigabe); auditiert `actor="ui"`; 400 bei gesperrter (`locked`) Regel |
| `POST /rules/{id}/delete` | Löschen per Soft-Delete (`RuleManager.delete`), Versionshistorie bleibt, per Rollback wiederherstellbar; auditiert `actor="ui"` |
| `GET /rules/{id}/conditions` | Read-only: aktuelle Bedingungsauswertung (`Engine.explain`) je geladener Instanz als Trace-Baum `{kind, result, detail, children}`; `result` true/false/null (unbekannt) |
| `GET /config` | `{"ha_url"}`: HTTP(S)-Basis-URL von Home Assistant, abgeleitet aus `HA_URL` (für Deep Links), sonst `null` |
| `GET /streams` | Statestream-Statistik: `source` (`ws`/`mqtt`), `base_topic`, `synced`, `mqtt_connected`, `messages_per_min`, `total_messages`, `ignored_messages`, `entities[]` mit `state_per_min`, `messages_per_min`, `last_state`, `age_s` (Fenster 5 min) |
| `GET /proxy` | Status des Modell-Proxys: `available`, `enabled`, `dry_run`, `paused`, `clients[]`, `counters`, `log[]` (letzte 200 Befehle). Ein/Aus liegt **nicht** unter `/ui`, sondern unter `POST /proxy/control/enabled` (ADMIN_TOKEN), siehe `docs/mqtt.md` |
| `/entities`, `/entities/{id}/rules` | Geräte-Ansicht (Rollen: trigger, condition, action, alert) |
| `/overview` | Gruppen nach Area/Tag/Ziel, Heatmap, Shadow-/Fehler-Regeln |
| `/events` | SSE: `hello`, `state`, `run`, `alerts` (nur Änderungen) |

## Graph-Modell
- Knoten `{id, kind, type, label, column, data}`; Arten und Spalten: trigger 0; window/condition/for 1; entity 2; alert/action_group/action 3.
- Kanten `{id, source, target, kind, label}` mit `flow`, `branch` (then/else/choose), `uses` (zu Entity-Knoten).
- IDs: `trigger:{i}`/`trigger:derived`, `window`, `cond:c.0.1` (+`:merge`), `for`, `alert`, `phase:{actions|on_activate|on_clear}`, `action:{phase}:{pfad}` (Pfad wie `StepResult.path` des Executors), `entity:{entity_id}`.
- Entity-Knoten tragen Name, Area, Domain, Zustand und `stale`; Template-IDs (`{{ … }}`) werden nicht als Entity gezeigt.
- Lauf-Trace (`run_id`): `run.nodes` (Ergebnis je Knoten), `run.highlight` (Knoten und Kanten des genommenen Pfads).

Das Frontend rendert nur; der Builder ist die einzige Quelle der Darstellung.
