<script lang="ts">
  import { get } from './api';
  import type { StreamEntity, Streams } from './types';

  // Rein lesend: Statestream-Statistik der Bridge (GET /ui/api/streams), alle 2 s neu.
  let data = $state<Streams | null>(null);
  let error = $state<string | null>(null);
  let filter = $state('');
  let domain = $state('');
  let sort = $state<'rate' | 'name' | 'age'>('rate');

  async function load() {
    try {
      data = await get<Streams>('/streams');
      error = null;
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
  }
  $effect(() => {
    load();
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  });

  const domains = $derived([...new Set((data?.entities ?? []).map((e) => e.domain))].sort());
  const rows = $derived.by(() => {
    const q = filter.trim().toLowerCase();
    const list = (data?.entities ?? []).filter(
      (e) => (!domain || e.domain === domain) && (!q || e.entity_id.toLowerCase().includes(q))
    );
    const by: Record<typeof sort, (a: StreamEntity, b: StreamEntity) => number> = {
      rate: (a, b) => b.messages_per_min - a.messages_per_min || a.entity_id.localeCompare(b.entity_id),
      name: (a, b) => a.entity_id.localeCompare(b.entity_id),
      age: (a, b) => a.age_s - b.age_s
    };
    return [...list].sort(by[sort]);
  });
  const fmtAge = (s: number) => (s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`);
  const level = (r: number) => (r >= 30 ? 'crit' : r >= 6 ? 'warn' : '');
</script>

<h2>State Streams</h2>
{#if error}<p class="err">{error}</p>{/if}
{#if data}
  {#if data.source !== 'mqtt'}
    <p class="callout">Zustandsquelle ist <b>{data.source ?? '–'}</b>. Für den MQTT-Statestream
      <code>STATE_SOURCE=mqtt</code> setzen.</p>
  {:else}
    <div class="callout" data-testid="stream-summary">
      <span class="badge" class:st-active={data.mqtt_connected}>{data.mqtt_connected ? 'MQTT verbunden' : 'MQTT getrennt'}</span>
      <span class="badge" class:st-active={data.synced}>{data.synced ? 'synchron' : 'Vollsync läuft'}</span>
      <span>Basis-Topic <code>{data.base_topic}/#</code></span>
      <span>{data.entities.length} Entities</span>
      <span>{data.messages_per_min ?? 0} Nachrichten/min</span>
      <span class="sub">gesamt {data.total_messages ?? 0}, ignoriert (Discovery) {data.ignored_messages ?? 0}</span>
    </div>
    <div class="filters">
      <input placeholder="Entity filtern…" bind:value={filter} />
      <select bind:value={domain}>
        <option value="">alle Domains</option>
        {#each domains as d}<option value={d}>{d}</option>{/each}
      </select>
      <select bind:value={sort}>
        <option value="rate">nach Frequenz</option>
        <option value="age">zuletzt aktualisiert</option>
        <option value="name">nach Name</option>
      </select>
    </div>
    <table data-testid="streams">
      <thead>
        <tr><th>Entity</th><th>Zustand</th><th>Zustände/min</th><th>Nachr./min</th><th>Zustände</th><th>Nachr.</th><th>Alter</th></tr>
      </thead>
      <tbody>
        {#each rows as e (e.entity_id)}
          <tr>
            <td><a href="#/devices/{encodeURIComponent(e.entity_id)}">{e.entity_id}</a></td>
            <td>{e.last_state ?? '–'}</td>
            <td class={level(e.state_per_min)}>{e.state_per_min}</td>
            <td class={level(e.messages_per_min)}>{e.messages_per_min}</td>
            <td>{e.state_messages}</td>
            <td>{e.messages}</td>
            <td>{fmtAge(e.age_s)}</td>
          </tr>
        {/each}
      </tbody>
    </table>
    <p class="hint">Frequenz über die letzten 5 Minuten. „Nachr.“ zählt auch Attribut- und Zeitstempel-Topics
      (<code>publish_attributes</code>/<code>publish_timestamps</code>). Viele hochfrequente Sensoren lassen sich in HA
      per <code>include</code>/<code>exclude</code> aus dem Statestream nehmen.</p>
  {/if}
{/if}

<style>
  .crit { color: var(--crit); }
  .warn { color: var(--warn); }
</style>
