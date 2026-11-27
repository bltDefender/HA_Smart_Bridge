<script lang="ts">
  import { get, post } from './api';
  import { STATUS_LABEL, when } from './format';
  import RuleKind from './RuleKind.svelte';
  import type { RuleDecisionResult, RuleSummary } from './types';

  let q = $state('');
  let area = $state('');
  let tag = $state('');
  let kind = $state('');
  let status = $state('');
  let createdBy = $state('');
  let rules = $state<RuleSummary[]>([]);
  let all = $state<RuleSummary[]>([]);
  let semantic = $state(false);
  let error = $state('');
  let deciding = $state<string | null>(null);

  const areas = $derived([...new Set(all.flatMap((r) => r.areas))].sort());
  const tags = $derived([...new Set(all.flatMap((r) => r.tags))].sort());
  const pending = $derived(all.filter((r) => r.status === 'shadow'));

  async function load() {
    try {
      const res = await get<{ rules: RuleSummary[]; semantic: boolean }>('/rules', {
        q, area, tag, status, created_by: createdBy
      });
      rules = kind ? res.rules.filter((r) => (r.time_kinds.length > 0) === (kind === 'time')) : res.rules;
      semantic = res.semantic;
      all = (await get<{ rules: RuleSummary[] }>('/rules')).rules;
      error = '';
    } catch (e) {
      error = String(e);
    }
  }

  async function decide(id: string, decision: 'approved' | 'rejected') {
    deciding = id;
    try {
      await post<RuleDecisionResult>(`/rules/${id}/decision`, { decision });
      await load();
    } catch (e) {
      error = String(e);
    } finally {
      deciding = null;
    }
  }

  let timer: ReturnType<typeof setTimeout>;
  $effect(() => {
    [q, area, tag, kind, status, createdBy];
    clearTimeout(timer);
    timer = setTimeout(load, 200);
    return () => clearTimeout(timer);
  });
</script>

<h2>Regeln</h2>
{#if pending.length}
  <div class="callout pending-banner" data-testid="pending-approval-banner">
    <strong>Wartet auf Freigabe ({pending.length}):</strong>
    {#each pending as r (r.id)}
      <span class="pending-item">
        <a href="#/rules/{r.id}">{r.title ?? r.id}</a>
        <button disabled={deciding === r.id} onclick={() => decide(r.id, 'approved')}>Freigeben</button>
        <button disabled={deciding === r.id} onclick={() => decide(r.id, 'rejected')}>Ablehnen</button>
      </span>
    {/each}
  </div>
{/if}
<div class="filters">
  <input type="search" placeholder="Suche (semantisch)…" bind:value={q} />
  <select bind:value={area}><option value="">Area</option>{#each areas as a}<option>{a}</option>{/each}</select>
  <select bind:value={tag}><option value="">Tag</option>{#each tags as t}<option>{t}</option>{/each}</select>
  <select bind:value={kind}>
    <option value="">Art</option><option value="time">Zeitbasiert</option><option value="rule">Regelbasiert</option>
  </select>
  <select bind:value={status}>
    <option value="">Status</option>{#each Object.entries(STATUS_LABEL) as [k, l]}<option value={k}>{l}</option>{/each}
  </select>
  <select bind:value={createdBy}>
    <option value="">created_by</option>{#each ['claude', 'manual', 'file'] as c}<option>{c}</option>{/each}
  </select>
</div>
{#if error}<p class="err">{error}</p>{/if}
{#if q && semantic}<p class="hint">Semantische Treffer, nach Relevanz sortiert.</p>{/if}
<table data-testid="rule-table">
  <thead><tr><th>Regel</th><th>Status</th><th>Ziel</th><th>Area</th><th>Zuletzt</th></tr></thead>
  <tbody>
    {#each rules as r (r.id)}
      <tr>
        <td>
          <RuleKind kinds={r.time_kinds} /><a href="#/rules/{r.id}">{r.title ?? r.id}</a>
          <div class="sub">{r.id}{#each r.tags as t} <span class="tag">{t}</span>{/each}</div>
        </td>
        <td>
          <span class="badge st-{r.status}">{STATUS_LABEL[r.status] ?? r.status}</span>
          {#if r.alert_active}<span class="badge sev-{r.severity}">Alert</span>{/if}
        </td>
        <td>{r.target ?? '–'}</td>
        <td>{r.areas.join(', ') || '–'}</td>
        <td>{when(r.last_fired)}</td>
      </tr>
    {:else}
      <tr><td colspan="5" class="hint">Keine Regeln.</td></tr>
    {/each}
  </tbody>
</table>
