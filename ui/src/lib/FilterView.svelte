<script lang="ts">
  import { adminGet, adminPost, adminToken, setAdminToken } from './adminApi';
  import type { FilterDevice, FilterEntity, FilterOverview } from './types';

  // Include-Filter für den HA-Statestream. Schreibt nur config/statestream_filter.yaml der
  // Bridge (über /admin/api, ADMIN_TOKEN); das erzeugte YAML übernimmt man in HA selbst.
  let token = $state(adminToken() ?? '');
  let unlocked = $state(!!adminToken());
  let data = $state<FilterOverview | null>(null);
  let error = $state<string | null>(null);
  let busy = $state<string | null>(null);
  let q = $state('');
  let kind = $state('');
  let only = $state<'all' | 'in' | 'out'>('all');
  let open = $state<Set<string>>(new Set());
  let copied = $state(false);

  async function load(fresh = false) {
    try {
      data = await adminGet<FilterOverview>(`/streamfilter${fresh ? '?fresh=true' : ''}`);
      error = null;
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
  }
  $effect(() => {
    if (unlocked) load();
  });
  function unlock() {
    if (!token.trim()) return;
    setAdminToken(token.trim());
    unlocked = true;
  }

  const key = (d: FilterDevice) => d.device_id ?? '_none';
  function toggleOpen(d: FilterDevice) {
    const n = new Set(open);
    n.has(key(d)) ? n.delete(key(d)) : n.add(key(d));
    open = n;
  }
  async function setDevice(d: FilterDevice, include: boolean) {
    if (!d.device_id) return;
    busy = d.device_id;
    try {
      await adminPost('/streamfilter/devices', { id: d.device_id, include });
      await load();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      busy = null;
    }
  }
  async function setEntity(e: FilterEntity, include: boolean) {
    busy = e.entity_id;
    try {
      await adminPost('/streamfilter/entities', { id: e.entity_id, include });
      await load();
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      busy = null;
    }
  }
  async function copyYaml() {
    if (!data) return;
    await navigator.clipboard.writeText(data.yaml);
    copied = true;
    setTimeout(() => (copied = false), 1500);
  }

  const kinds = $derived([...new Set((data?.devices ?? []).flatMap((d) => d.kinds))].sort());
  const entityMatch = (e: FilterEntity, d: FilterDevice) => {
    const s = q.trim().toLowerCase();
    const text = !s || [e.entity_id, e.name, d.name, d.area ?? '', d.manufacturer ?? ''].some((x) => x.toLowerCase().includes(s));
    const k = !kind || e.kind === kind;
    const o = only === 'all' || (only === 'in' ? e.streamed : !e.streamed);
    return text && k && o;
  };
  const view = $derived(
    (data?.devices ?? [])
      .map((d) => ({ d, ents: d.entities.filter((e) => entityMatch(e, d)) }))
      .filter((x) => x.ents.length)
  );
  const filtering = $derived(!!(q.trim() || kind || only !== 'all'));
</script>

<h2>Statestream-Filter</h2>
{#if !unlocked}
  <p class="hint">Der Filter wird mit dem Admin-Token bearbeitet.</p>
  <div class="filters">
    <input type="password" placeholder="Admin-Token" bind:value={token} onkeydown={(e) => e.key === 'Enter' && unlock()} />
    <button onclick={unlock}>Entsperren</button>
  </div>
{:else}
  {#if error}<p class="err">{error}</p>{/if}
  {#if data}
    <div class="callout">
      <span><b>{data.included_entities}</b> von {data.total_entities} Entities im Filter</span>
      <span class="sub">davon {data.required_count} automatisch (Regeln/3D-Modell)</span>
      <button onclick={() => load(true)}>Registry neu laden</button>
    </div>
    <div class="filters">
      <input placeholder="Gerät, Entity, Raum suchen…" bind:value={q} />
      <select bind:value={kind}>
        <option value="">alle Arten</option>
        {#each kinds as k}<option value={k}>{k}</option>{/each}
      </select>
      <select bind:value={only}>
        <option value="all">alle</option>
        <option value="in">nur im Filter</option>
        <option value="out">nur nicht im Filter</option>
      </select>
    </div>

    <div class="fl-grid">
      <div class="fl-tree" data-testid="filter-tree">
        {#each view as { d, ents } (key(d))}
          {@const isOpen = filtering || open.has(key(d))}
          <section class="fl-dev" class:inc={d.included}>
            <header>
              <button class="fl-tog" onclick={() => toggleOpen(d)} aria-expanded={isOpen}>{isOpen ? '▾' : '▸'}</button>
              <div class="fl-title" role="button" tabindex="0" onclick={() => toggleOpen(d)} onkeydown={(e) => e.key === 'Enter' && toggleOpen(d)}>
                <b>{d.name}</b>
                <span class="sub">{[d.area, [d.manufacturer, d.model].filter(Boolean).join(' ')].filter(Boolean).join(' · ')}</span>
                <span class="fl-kinds">{#each d.kinds as k}<span class="tag">{k}</span>{/each}</span>
              </div>
              <span class="sub fl-cnt">{d.streamed_count}/{d.entity_count}{d.messages_per_min ? ` · ${d.messages_per_min}/min` : ''}</span>
              {#if d.device_id}
                {#if d.included}
                  <button class="fl-del" disabled={busy === d.device_id} onclick={() => setDevice(d, false)}>Vom Filter löschen</button>
                {:else}
                  <button class="fl-add" disabled={busy === d.device_id} onclick={() => setDevice(d, true)}>Gerät aufnehmen</button>
                {/if}
              {/if}
            </header>
            {#if isOpen}
              <table>
                <tbody>
                  {#each ents as e (e.entity_id)}
                    <tr class:fl-on={e.streamed}>
                      <td><span class="tag">{e.kind}</span></td>
                      <td>{e.name}<br /><span class="sub">{e.entity_id}</span></td>
                      <td class="sub">{e.state ?? '–'}{e.stale ? ' (stale)' : ''}</td>
                      <td class="sub">{e.messages_per_min ? `${e.messages_per_min}/min` : ''}</td>
                      <td class="fl-act">
                        {#if e.included_direct}
                          <button class="fl-del" disabled={busy === e.entity_id} onclick={() => setEntity(e, false)}>Vom Filter löschen</button>
                        {:else if e.required}
                          <span class="badge st-active" title="Wird automatisch aufgenommen">{e.required}</span>
                        {:else if d.included}
                          <span class="badge" title="Über das Gerät im Filter">über Gerät</span>
                        {:else}
                          <button class="fl-add" disabled={busy === e.entity_id} onclick={() => setEntity(e, true)}>Aufnehmen</button>
                        {/if}
                      </td>
                    </tr>
                  {/each}
                </tbody>
              </table>
            {/if}
          </section>
        {/each}
      </div>

      <aside class="fl-yaml">
        <h3>Für <code>configuration.yaml</code></h3>
        <p class="hint">Ersetzt den bisherigen <code>mqtt_statestream</code>-Block. Geräte sind in ihre Entities aufgelöst
          (HA kann nicht nach Geräten filtern). Danach HA neu starten.</p>
        <button onclick={copyYaml}>{copied ? 'Kopiert ✓' : 'YAML kopieren'}</button>
        <pre data-testid="filter-yaml">{data.yaml}</pre>
      </aside>
    </div>
  {:else}
    <p class="sub">Lade Geräte aus Home Assistant…</p>
  {/if}
{/if}

<style>
  .fl-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(300px, 420px); gap: 1rem; align-items: start; }
  @media (max-width: 1100px) { .fl-grid { grid-template-columns: 1fr; } }
  .fl-dev { border: 1px solid var(--line); border-left: 8px solid var(--dim); border-radius: 0 14px 14px 0; margin-bottom: 6px; background: var(--panel); }
  .fl-dev.inc { border-left-color: var(--ok); }
  .fl-dev header { display: flex; align-items: center; gap: .5rem; padding: .35rem .6rem; }
  .fl-tog { background: transparent; border: 0; color: inherit; font-size: 16px; padding: 0 .2rem; cursor: pointer; }
  .fl-title { flex: 1; display: flex; flex-wrap: wrap; gap: .5rem; align-items: baseline; cursor: pointer; min-width: 0; }
  .fl-kinds { display: inline-flex; gap: .25rem; flex-wrap: wrap; }
  .fl-cnt { white-space: nowrap; }
  .fl-add { background: var(--l-sky); color: #000; }
  .fl-del { background: var(--l-rose); color: #000; }
  .fl-act { text-align: right; white-space: nowrap; }
  tr.fl-on td:first-child { box-shadow: inset 4px 0 0 var(--ok); }
  .fl-yaml { position: sticky; top: .5rem; }
  .fl-yaml pre { max-height: 65vh; overflow: auto; background: #111; border: 1px solid var(--line); border-radius: 6px; padding: .6rem; font-size: 12px; }
</style>
